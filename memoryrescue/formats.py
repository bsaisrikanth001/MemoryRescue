"""Recognising files by their content.

Each finder gets the card (or image) and a start offset and returns
(extension, end, status), or None if it isn't really a file.
  WHOLE   - structure checked to the end, so scanning resumes after the file
  LIKELY  - complete as far as we can tell, but may contain foreign data
  DAMAGED - part of the file is missing
"""
import re
import struct

from . import sony
from .card import MB

WHOLE, LIKELY, DAMAGED = "whole", "likely", "damaged"


def find_jpg(d, start):
    pos, has_image = start + 2, False
    while pos + 4 <= len(d) and d[pos] == 0xFF:
        marker = d[pos + 1]
        if marker == 0xD9:
            return "jpg", pos + 2, WHOLE
        if marker == 0xFF:
            pos += 1
            continue
        if marker < 0xC0 or 0xD0 <= marker <= 0xD8:
            break
        pos += 2 + int.from_bytes(d[pos + 2:pos + 4], "big")
        has_image = has_image or marker == 0xDA
        if marker == 0xDA:  # image data runs until the next real marker
            for pos in range(pos, min(pos + 100 * MB, len(d)), MB):
                m = JPG_MARKER.search(d[pos:pos + MB + 1])
                if m:
                    pos += m.start()
                    break
            else:
                break
    if pos - start < 4096 or not has_image:
        return None
    return "jpg", min(pos, len(d)), DAMAGED


JPG_MARKER = re.compile(rb"\xff[^\x00\xd0-\xd7\xff]", re.S)


def find_png(d, start):
    pos = start + 8
    while re.fullmatch(rb"[A-Za-z]{4}", d[pos + 4:pos + 8]):
        kind = d[pos + 4:pos + 8]
        pos += 12 + int.from_bytes(d[pos:pos + 4], "big")
        if pos > len(d):
            break
        if kind == b"IEND":
            return "png", pos, WHOLE
    return ("png", pos, DAMAGED) if start + 4096 < pos <= len(d) else None


BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"udta",
         b"meta", b"moof", b"mfra", b"sidx", b"styp", b"pnot", b"prft", b"emsg"}


def find_mp4(d, start):
    """MP4, MOV, 3GP, HEIC and CR3 are all a chain of [size][type] boxes."""
    brand = d[start + 8:start + 12]
    if brand == b"qt  ":
        ext = "mov"
    elif brand == b"crx ":
        ext = "cr3"
    elif brand in (b"heic", b"heix", b"hevc", b"mif1", b"msf1"):
        ext = "heic"
    elif brand.startswith(b"3g"):
        ext = "3gp"
    else:
        ext = "mp4"

    pos, seen = start, []
    while d[pos + 4:pos + 8] in BOXES:
        size = int.from_bytes(d[pos:pos + 4], "big")
        if size == 1:
            size = int.from_bytes(d[pos + 8:pos + 16], "big")
        if size < 8 or pos + size > len(d):
            break
        seen.append(d[pos + 4:pos + 8])
        pos += size
    if b"mdat" not in seen:
        return None
    if not (b"meta" if ext == "heic" else b"moov") in seen:
        if d[start + sony.HEADER - 12:start + sony.HEADER - 8] == b"mdat":
            return None  # stored in pieces: sony.py rejoins it
        return ext, pos, DAMAGED
    # A box found right after the media data proves the data is in one piece.
    return ext, pos, LIKELY if seen[-1] == b"mdat" else WHOLE


def find_riff(d, start):
    """AVI and WAV. AVIs over 1 GB continue in extra RIFF 'AVIX' sections."""
    ext = "avi" if d[start + 8:start + 12] == b"AVI " else "wav"
    end = start + 8 + int.from_bytes(d[start + 4:start + 8], "little")
    while d[end:end + 4] == b"RIFF" and d[end + 8:end + 12] == b"AVIX":
        end += 8 + int.from_bytes(d[end + 4:end + 8], "little")
    if end - start < 1024:
        return None
    return ext, min(end, len(d)), LIKELY if end <= len(d) else DAMAGED


def find_mts(d, start):
    """AVCHD camcorder video: 192-byte packets, each with 0x47 at byte 4."""
    pos, step = start, 192 * 4096
    while True:
        sync = d[pos + 4:pos + step:192]
        good = len(sync) - len(sync.lstrip(b"G"))
        pos += good * 192
        if good < 4096:
            break
    return ("mts", min(pos, len(d)), WHOLE) if pos - start > MB else None


TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}


def find_raw(d, start):
    """ARW, NEF, CR2 and DNG photos are TIFF files: follow every table to see how far the data reaches."""
    order = "<" if d[start:start + 2] == b"II" else ">"
    head = d[start:start + 16]
    ext = "cr2" if head[8:10] == b"CR" else None
    end, tables, seen = start + 8, [struct.unpack(order + "I", head[4:8])[0]], set()
    while tables:
        at = tables.pop()
        if at in seen or not 8 <= at < 300 * MB or len(seen) > 50:
            continue
        seen.add(at)
        at += start
        count = struct.unpack(order + "H", d[at:at + 2].ljust(2, b"\0"))[0]
        raw = d[at + 2:at + 6 + 12 * count]
        if not 0 < count < 1000 or len(raw) < 12 * count + 4:
            return None
        end = max(end, at + 6 + 12 * count)
        values = {}
        for n in range(count):
            tag, kind, length = struct.unpack_from(order + "HHI", raw, 12 * n)
            if kind not in TYPE_SIZES:
                return None
            size, value = TYPE_SIZES[kind] * length, raw[12 * n + 8:12 * n + 12]
            if size > 4:
                value_at = start + struct.unpack(order + "I", value)[0]
                if size > 300 * MB or value_at + size > len(d):
                    return None
                end = max(end, value_at + size)
                value = d[value_at:value_at + min(size, MB)]
            if kind in (3, 4, 13):
                letter = "H" if kind == 3 else "I"
                length = min(length, len(value) // TYPE_SIZES[kind])
                values[tag] = struct.unpack_from(f"{order}{length}{letter}", value)
            elif tag == 0x10F:  # camera maker
                ext = ext or {b"SONY": "arw", b"NIKO": "nef"}.get(value[:4])
            elif tag == 0xC612:  # DNG version
                ext = "dng"
        # Image data: strips, tiles and embedded previews, as lists of positions and sizes.
        for where, sizes in ((0x111, 0x117), (0x144, 0x145), (0x201, 0x202)):
            for a, size in zip(values.get(where, ()), values.get(sizes, ())):
                end = max(end, start + a + size)
        tables += [*values.get(0x14A, ()), *values.get(0x8769, ()),
                   struct.unpack_from(order + "I", raw, 12 * count)[0]]
    if not ext or end - start < 100_000:
        return None
    return ext, min(end, len(d)), LIKELY if end <= len(d) else DAMAGED


SIGNATURES = re.compile(
    rb"(?P<jpg>\xff\xd8\xff[\xc0\xc4\xdb\xe0-\xef\xfe])"
    rb"|(?P<png>\x89PNG\r\n\x1a\n)"
    rb"|(?P<mp4>\x00\x00..ftyp)"
    rb"|(?P<moov>....moov)"
    rb"|(?P<raw>II\x2a\x00|MM\x00\x2a)"
    rb"|(?P<riff>RIFF....(?:AVI |WAVE))"
    rb"|(?P<mts>.{4}G.{191}G.{191}G)", re.S)
FINDERS = {"jpg": find_jpg, "png": find_png, "mp4": find_mp4, "riff": find_riff, "mts": find_mts,
           "raw": find_raw}
