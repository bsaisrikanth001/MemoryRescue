"""Rejoin Sony videos (XAVC), which the camera stores on the card in separate pieces.

On a formatted card each clip is an index ("moov") in one 128 KB cluster, the file's header soon
after it, and the footage elsewhere, in one or more runs. The index lists the position and size of
every frame, so footage belongs to a clip only if frames are found exactly where it says.
"""
import re
import struct

CLUSTER = 128 * 1024
HEADER = CLUSTER  # the footage starts this far into the finished file
# Sony stores a small camera-data record ("rtmd") with every frame; each starts with these bytes.
RTMD = re.compile(rb"\x00\x1c\x01\x00")


def u32(b):
    return int.from_bytes(b, "big")


def boxes(d, start, end):
    """Yield (type, content start, box end) for the boxes in d[start:end]."""
    while start + 8 <= end:
        size = u32(d[start:start + 4])
        if size < 8 or start + size > end:
            return
        yield d[start + 4:start + 8], start + 8, start + size
        start += size


def child(d, box, *path):
    for name in path:
        box = next((a, b) for kind, a, b in boxes(d, *box) if kind == name)
    return box


def samples(d, trak):
    """Return (format, [(file offset, size), ...]) for a video or camera-data track, else None."""
    table = {kind: a for kind, a, _ in boxes(d, *child(d, trak, b"mdia", b"minf", b"stbl"))}
    kind = d[table[b"stsd"] + 12:table[b"stsd"] + 16]
    if kind not in (b"rtmd", b"avc1", b"hvc1"):
        return None
    a = table[b"stsz"]
    fixed, count = struct.unpack_from(">II", d, a + 4)
    sizes = [fixed] * count if fixed else struct.unpack_from(f">{count}I", d, a + 12)
    width, a = ("I", table[b"stco"]) if b"stco" in table else ("Q", table[b"co64"])
    chunks = struct.unpack_from(f">{u32(d[a + 4:a + 8])}{width}", d, a + 8)
    a = table[b"stsc"]
    runs = [struct.unpack_from(">II", d, a + 8 + 12 * i) for i in range(u32(d[a + 4:a + 8]))]
    out, run = [], 0
    for number, offset in enumerate(chunks, 1):
        if run + 1 < len(runs) and runs[run + 1][0] <= number:
            run += 1
        for size in sizes[len(out):len(out) + runs[run][1]]:
            out.append((offset, size))
            offset += size
    return kind, out


def recorded(card, pos):
    """Recording time by the camera's clock, as a Unix time (0 if unknown)."""
    if card[pos + 12:pos + 16] != b"mvhd":
        return 0
    return max(u32(card[pos + 20:pos + 24]) - 2082844800, 0)  # MP4 counts from 1904


class Clip:
    def __init__(self, card, pos):
        """Read the index at pos. Raises ValueError and the like if it isn't a Sony clip."""
        length = u32(card[pos:pos + 4])
        if length > 64 * 1024 * 1024:
            raise ValueError("not an index")
        data = card[pos:pos + -(-length // CLUSTER) * CLUSTER]
        found = (samples(data, (a, b)) for kind, a, b in boxes(data, 8, length) if kind == b"trak")
        tracks = dict(t for t in found if t)
        self.rtmd = tracks[b"rtmd"]
        self.frames = tracks.get(b"avc1") or tracks[b"hvc1"]
        self.card = card
        self.pos = pos
        self.tail_size = max(end for _, _, end in boxes(data, 0, len(data)))
        # The header is in the next cluster; clusters are 128 KB or more, depending on the card.
        for self.header in range(pos + len(data), pos + len(data) + 8 * CLUSTER, CLUSTER):
            if card[self.header + 4:self.header + 8] == b"ftyp":
                break
        last = card[self.header + HEADER - 16:self.header + HEADER]
        size = u32(last[:4])
        if size == 1:
            size = int.from_bytes(last[8:], "big")
        self.end = HEADER - 16 + size  # where the footage ends in the file
        if last[4:8] != b"mdat" or self.end < sum(self.frames[-1]):
            raise ValueError("no matching header")

    def frame_ok(self, frame, runs):
        """Check a frame's chain of [length][data] units adds up to its exact size."""
        pos, end = frame[0], frame[0] + frame[1]
        while pos < end:
            raw = b"".join(self.card[a:b] for a, b in pieces(runs, pos, pos + 4))
            if len(raw) < 4 or not u32(raw):
                return False
            pos += 4 + u32(raw)
        return pos == end

    def locate(self, index, index_set):
        """Find the footage. Returns (runs, number of good frames); a run is (file offset, shift to card)."""
        runs, good, near = [], 0, self.header
        while good < len(self.frames):
            # The footage continues where camera-data records have the right spacing and the next
            # frame is intact. Prefer the closest match after the previous run.
            start = self.frames[good][0] if runs else 0
            anchor = next((i for i, r in enumerate(self.rtmd[:-1]) if r[0] >= start), None)
            if anchor is None:
                break
            offset, next_offset = self.rtmd[anchor][0], self.rtmd[anchor + 1][0]
            after = next((i for i, f in enumerate(self.frames) if f[0] > offset), None)
            if after is None:
                break
            shifts = [p - offset for p in index.get(offset % CLUSTER, ())
                      if p - offset + next_offset in index_set]
            shifts.sort(key=lambda s: (s < near, abs(s - near)))
            shift = next((s for s in shifts if self.frame_ok(self.frames[after], [(0, s)])), None)
            if shift is None and not runs:
                # With clusters over 128 KB, footage starts in the header's own cluster, then jumps.
                runs = [(0, self.header)]
                continue
            if shift is None:
                break
            cut = self.find_cut(runs, shift, max(good - 1, 0), after) if runs else 0
            if cut is None:
                break
            runs.append((cut, shift))
            near = shift
            while good < len(self.frames) and self.frame_ok(self.frames[good], runs):
                good += 1
        return runs, good

    def find_cut(self, runs, shift, first, last):
        """Find the cluster boundary where the footage jumps, so that every frame around it is intact."""
        low = self.frames[first][0] // CLUSTER + 1
        high = self.frames[last][0] // CLUSTER
        cuts = [c * CLUSTER for c in range(low, high + 1) if c * CLUSTER > runs[-1][0]]
        # Jumps happen between the card's larger allocation blocks, so try the roundest positions first.
        def roundness(cut):
            a, b = cut + runs[-1][1], cut + shift
            return -min(a & -a, b & -b)
        for cut in sorted(cuts, key=roundness):
            if all(self.frame_ok(f, runs + [(cut, shift)]) for f in self.frames[first:last + 1]):
                return cut
        return None


def pieces(runs, start, end):
    """Map a file range to (start, end) ranges on the card."""
    for i, (a, shift) in enumerate(runs):
        b = runs[i + 1][0] if i + 1 < len(runs) else end
        if max(a, start) < min(b, end):
            yield max(a, start) + shift, min(b, end) + shift
