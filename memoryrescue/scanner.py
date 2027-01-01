"""Scan a card for files, without saving anything, then save the ones the user wants."""
import os
import re
import shutil
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from . import sony
from .card import MB, SECTOR, CardError
from .formats import DAMAGED, FINDERS, LIKELY, SIGNATURES, WHOLE
from .names import BOOT, LISTING, Names

VIDEO = {"mp4", "mov", "3gp", "avi", "mts"}
SOUND = {"wav"}
SAME_TYPE = {"jpeg": "jpg", "hif": "heic", "heif": "heic", "m4v": "mp4", "qt": "mov", "m2ts": "mts"}
EXIF_DATE = re.compile(rb"((?:19|20)\d\d):([01]\d):([0-3]\d) ([0-2]\d):([0-5]\d):([0-5]\d)\0")
SPARE = 1000 * MB  # never fill a drive beyond this


@dataclass
class Item:
    """A file found on the card. parts are (offset in the file, position on the card, length)."""
    ext: str
    status: str
    parts: list
    size: int
    date: Optional[datetime] = None
    name: Optional[str] = None
    preview: Optional["Item"] = field(default=None, repr=False)  # small picture of a video

    @property
    def start(self):
        return self.parts[0][1]

    @property
    def kind(self):
        return "Video" if self.ext in VIDEO else "Sound" if self.ext in SOUND else "Photo"

    @property
    def filename(self):
        if self.name:
            return re.sub(r'[/:\\?*"<>|\0-\x1f]', "_", self.name)
        date = self.date.strftime("%Y-%m-%d %H.%M.%S ") if self.date else ""
        return f"{date}{self.start // SECTOR:010d}.{self.ext}"


@dataclass
class Result:
    items: list
    lost_videos: int  # the index was found, but the footage is gone


class Stopped(Exception):
    pass


def scan(card, progress=lambda stage, fraction, found: None, stopped=lambda: False):
    """Read the whole card once and return a Result."""
    items, indexes, records, names = [], [], [], Names()
    pos, size, next_block = 0, len(card), 0
    while pos < size:
        if pos >= next_block:
            if stopped():
                raise Stopped
            progress("Scanning", pos / size, len(items))
            block = pos // MB * MB
            records += [block + m.start() for m in sony.RTMD.finditer(card[block:block + MB + 3])]
            next_block = block + MB
        sector = card[pos:pos + SECTOR]
        m = SIGNATURES.match(sector)  # files always start on a sector boundary
        if not m:
            if LISTING.match(sector) or BOOT.match(sector):
                names.look(card, pos)
            pos += SECTOR
            continue
        if m.lastgroup == "moov":
            indexes.append(pos)
        found = FINDERS[m.lastgroup](card, pos) if m.lastgroup in FINDERS else None
        if not found:
            pos += SECTOR
            continue
        ext, end, status = found
        items.append(Item(ext, status, [(0, pos, end - pos)], end - pos, find_date(card, pos, end, ext)))
        pos = -(-end // SECTOR) * SECTOR if status == WHOLE else pos + SECTOR

    clips, lost = rejoin_videos(card, indexes, records, progress, stopped, len(items))
    items = apply_names(card, items + clips, names.by_position())
    items = attach_previews(items)
    items.sort(key=lambda i: (i.date or datetime.min, i.filename), reverse=True)
    return Result(items, lost)


def rejoin_videos(card, indexes, records, progress, stopped, found):
    by_offset, items, lost = {}, [], 0
    for p in records:
        by_offset.setdefault(p % sony.CLUSTER, []).append(p)
    records = set(records)
    for n, pos in enumerate(indexes):
        if stopped():
            raise Stopped
        progress("Rejoining videos", n / len(indexes), found + len(items))
        try:
            clip = sony.Clip(card, pos)
        except (ValueError, KeyError, IndexError, StopIteration, struct.error):
            continue
        runs, good = clip.locate(by_offset, records)
        if not good:
            lost += 1
            continue
        whole = good == len(clip.frames)
        offset, parts = sony.HEADER, [(0, clip.header, sony.HEADER)]
        for a, b in sony.pieces(runs, offset, clip.end if whole else sum(clip.frames[good - 1])):
            parts.append((offset, a, b - a))
            offset += b - a
        parts.append((clip.end, clip.pos, clip.tail_size))
        recorded = sony.recorded(card, pos)
        items.append(Item("mp4", WHOLE if whole else DAMAGED, parts, clip.end + clip.tail_size,
                          datetime.fromtimestamp(recorded) if recorded else None))
    return items, lost


def find_date(card, start, end, ext):
    """When a photo or video was taken, by the camera's clock."""
    if ext in ("mp4", "mov", "3gp"):
        while start + 8 <= end:
            size = int.from_bytes(card[start:start + 4], "big")
            if card[start + 4:start + 8] == b"moov":
                recorded = sony.recorded(card, start)
                return datetime.fromtimestamp(recorded) if recorded else None
            if size == 1:
                size = int.from_bytes(card[start + 8:start + 16], "big")
            if size < 8:
                break
            start += size
    elif ext not in VIDEO | SOUND | {"png"}:
        m = EXIF_DATE.search(card[start:min(start + 256 * 1024, end)])
        try:
            return datetime(*map(int, m.groups())) if m else None
        except ValueError:
            pass
    return None


def apply_names(card, items, entries):
    """Give files their original names, and sizes where the structure alone leaves a remainder out."""
    inside = []
    for item in items:
        entry = entries.get(item.start)
        ext = entry and os.path.splitext(entry.name)[1][1:].lower()
        if not entry or SAME_TYPE.get(ext, ext) != item.ext:
            continue
        item.name = entry.name
        item.date = item.date or entry.modified
        # Cameras append a second preview to photos, which ends after the main picture does.
        if item.kind == "Photo" and len(item.parts) == 1 and item.size < entry.size < item.size + 50 * MB \
                and item.start + entry.size <= len(card):
            inside.append((item.start, item.start + entry.size))
            item.size = entry.size
            item.parts = [(0, item.start, entry.size)]
            if item.status == LIKELY and entry.contiguous:
                item.status = WHOLE
    inside.sort()
    kept, n = [], 0
    for item in sorted(items, key=lambda i: i.start):
        while n < len(inside) and inside[n][1] <= item.start:
            n += 1
        if not (n < len(inside) and inside[n][0] < item.start and item.kind == "Photo"):
            kept.append(item)
    return kept


def attach_previews(items):
    """Cameras store a small picture beside each video, taken the same second. Use it as the preview."""
    small = {}
    for item in items:
        if item.ext == "jpg" and item.size < 400_000 and item.date:
            small.setdefault(item.date, []).append(item)
    used = set()
    for item in items:
        near = [(item.date or datetime.min) + timedelta(seconds=s) for s in (0, 1, -1)] if item.date else []
        options = [p for date in near for p in small.get(date, ())]
        if item.kind == "Video" and options:
            item.preview = min(options, key=lambda p: abs(p.start - item.parts[-1][1]))
            used.add(id(item.preview))
    return [i for i in items if id(i) not in used]


def chunks(card, item, limit=None):
    """Yield (offset in the file, bytes) for an item, up to limit bytes of each part."""
    for offset, pos, length in item.parts:
        length = min(length, limit or length)
        for done in range(0, length, MB):
            yield offset + done, card[pos + done:pos + min(done + MB, length)]


def unused_path(folder, filename):
    base, ext = os.path.splitext(filename)
    path, n = os.path.join(folder, filename), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(folder, f"{base} ({n}){ext}")
    return path


def save(card, items, folder, progress=lambda stage, fraction, found: None, stopped=lambda: False):
    """Save items to folder; damaged ones go in folder/damaged. Returns how many were saved."""
    os.makedirs(folder, exist_ok=True)
    total, done = sum(i.size for i in items) or 1, 0
    for n, item in enumerate(items):
        if shutil.disk_usage(folder).free < item.size + SPARE:
            raise CardError(f"Saved {n} of {len(items)} files, then the drive was almost full. "
                            "Free some space or choose another drive, then save the rest.")
        target = os.path.join(folder, "damaged") if item.status == DAMAGED else folder
        os.makedirs(target, exist_ok=True)
        path = unused_path(target, item.filename)
        try:
            with open(path, "xb") as out:
                for offset, data in chunks(card, item):
                    if stopped():
                        raise Stopped
                    out.seek(offset)
                    out.write(data)
                    progress("Saving", (done + offset) / total, n)
        except BaseException:
            os.remove(path)
            raise
        if item.date:
            os.utime(path, (item.date.timestamp(),) * 2)
        done += item.size
    return len(items)
