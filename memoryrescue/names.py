"""Original file names, from folder listings that formatting leaves behind.

A quick format clears only the top folder, so the listings of folders like DCIM/100MSDCF usually
survive. Each entry says where its file starts, so a name is used only for a file found exactly there.
"""
import re
import struct
from datetime import datetime
from typing import NamedTuple, Optional

SECTOR = 512

# A sector of an exFAT listing starts with one of its record types, every 32 bytes.
EXFAT = rb"(?:[\x85\x05\xc0\x40\xc1\x41].{31}){2}"
# FAT32: 11 name characters, then an attribute byte, or a piece of a long name (attribute 0x0F).
FAT32 = rb"(?:[\xe5\x21-\x7e][\x20-\x7e]{10}[\x10\x20\x21]|[\x01-\x14\x41-\x54\xe5].{10}\x0f\x00).{20}"
LISTING = re.compile(rb"(?P<exfat>" + EXFAT + rb")|(?P<fat32>" + FAT32 + rb")", re.S)
BOOT = re.compile(rb"\xeb.\x90(?:EXFAT   |.{79}FAT32)", re.S)


class Entry(NamedTuple):
    name: str
    size: int
    modified: Optional[datetime]
    contiguous: bool  # known to be stored in one piece


def dos_time(date, time):
    try:
        return datetime((date >> 9) + 1980, date >> 5 & 15, date & 31,
                        time >> 11, time >> 5 & 63, min((time & 31) * 2, 59))
    except ValueError:
        return None


def geometry(boot, pos):
    """From a boot sector at pos, return (position of cluster 0, cluster size), or None."""
    if boot[3:11] == b"EXFAT   ":
        heap, shift = struct.unpack_from("<I", boot, 88)[0], boot[109]
        if shift > 16:
            return None
        per_cluster = 1 << shift
    else:
        per_cluster, reserved, fats = boot[13], struct.unpack_from("<H", boot, 14)[0], boot[16]
        heap = reserved + fats * struct.unpack_from("<I", boot, 36)[0]
    size = per_cluster * SECTOR
    return (pos + heap * SECTOR - 2 * size, size) if size else None


def read_exfat(data):
    """Yield (first cluster, Entry) for the files whose listing starts in the first sector of data."""
    for at in range(0, SECTOR, 32):
        if data[at] & 0x7F != 5 or not 2 <= data[at + 1] <= 18:
            continue
        records = [data[at + 32 * n:at + 32 * n + 32] for n in range(1, data[at + 1] + 1)]
        if len(records[-1]) < 32 or [r[0] & 0x7F for r in records] != [0x40] + [0x41] * (len(records) - 1):
            continue
        info = records[0]
        time, date = struct.unpack_from("<HH", data, at + 12)
        cluster, size = struct.unpack_from("<IQ", info, 20)
        name = b"".join(r[2:] for r in records[1:])[:2 * info[3]].decode("utf-16-le", "replace")
        yield cluster, Entry(name, size, dos_time(date, time), bool(info[1] & 2))


def read_fat32(data, before):
    """The same for FAT32. before is the preceding sector, which may hold the start of a long name."""
    data, long_name = before + data, {}
    for at in range(0, len(before) + SECTOR, 32):
        e = data[at:at + 32]
        if e[11] == 0x0F:
            if e[0] & 0x40 or e[0] == 0xE5 and not long_name:
                long_name = {}
            order = e[0] & 0x1F if e[0] != 0xE5 else 20 - len(long_name)
            long_name[order] = e[1:11] + e[14:26] + e[28:32]
            continue
        if at >= len(before) and e[11] & 0x18 == 0 and e[0] not in (0, 0x2E):
            base = b"_" + e[1:8] if e[0] == 0xE5 else e[:8]  # deleting replaces the first letter
            short = (base.rstrip() + b"." + e[8:11].rstrip()).decode("ascii", "replace")
            full = b"".join(long_name[n] for n in sorted(long_name)).decode("utf-16-le", "replace")
            full = full.split("\0")[0].rstrip("\uffff")
            high, time, date, low, size = struct.unpack_from("<HHHHI", e, 20)
            yield high << 16 | low, Entry(full or short, size, dos_time(date, time), False)
        long_name = {}


class Names:
    def __init__(self):
        self.volumes, self.entries = set(), []

    def look(self, card, pos):
        """Collect names if the sector at pos is part of a folder listing or a boot sector."""
        sector = card[pos:pos + SECTOR]
        if BOOT.match(sector):
            found = geometry(sector, pos)
            if found:
                self.volumes.add(found)
            return
        m = LISTING.match(sector)
        if m and m.lastgroup == "exfat":
            self.entries += read_exfat(card[pos:pos + 2 * SECTOR])
        elif m:
            self.entries += read_fat32(sector, card[max(pos - SECTOR, 0):pos])

    def by_position(self):
        """Return {position on the card: Entry}; the most recent name wins."""
        found = {}
        for cluster, entry in sorted(self.entries, key=lambda e: e[1].modified or datetime.min):
            for base, size in self.volumes:
                found[base + cluster * size] = entry
        return found
