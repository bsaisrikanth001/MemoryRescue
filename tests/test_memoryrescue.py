"""Builds small fake cards and checks that files come back byte for byte. No sample files needed."""
import io
import os
import random
import struct
import tempfile
import unittest
import zlib
from datetime import datetime

from memoryrescue import formats, names, scanner, sony
from memoryrescue.card import MB, Card, CardError

CLUSTER = 128 * 1024
rnd = random.Random(1)


def box(kind, *content):
    data = b"".join(content)
    return struct.pack(">I", 8 + len(data)) + kind + data


def jpg(size=20_000, date=b"2024:04:08 03:05:24"):
    def segment(marker, data):
        return b"\xff" + bytes([marker]) + struct.pack(">H", len(data) + 2) + data
    image = bytes(b for b in rnd.randbytes(size) if b != 0xFF)
    return b"\xff\xd8" + segment(0xE1, b"Exif\0\0" + date + b"\0") + segment(0xDB, bytes(65)) \
        + segment(0xDA, bytes(10)) + image + b"\xff\x00\xff\xd0" + image + b"\xff\xd9"


def png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", bytes(13)) + chunk(b"IDAT", rnd.randbytes(50_000)) + chunk(b"IEND", b"")


def mvhd(date):
    return box(b"mvhd", bytes(4), struct.pack(">II", int(date.timestamp()) + 2082844800, 0), bytes(88))


def mp4(brand=b"isom", index_first=False):
    moov, mdat = box(b"moov", mvhd(datetime(2025, 1, 2, 3, 4, 5))), box(b"mdat", rnd.randbytes(300_000))
    return box(b"ftyp", brand, bytes(8)) + (moov + mdat if index_first else mdat + moov)


def avi():
    def riff(kind, size):
        return b"RIFF" + struct.pack("<I", size + 4) + kind + rnd.randbytes(size)
    return riff(b"AVI ", 200_000) + riff(b"AVIX", 100_000)


def mts():
    return b"".join(rnd.randbytes(4) + b"G" + rnd.randbytes(187) for _ in range(12_000))


def raw(maker=b"SONY\0", order="<"):
    picture = rnd.randbytes(400_000)
    entries = [(0x10F, 2, len(maker), 200), (0x111, 4, 1, 512), (0x117, 4, 1, len(picture))]
    table = struct.pack(order + "H", len(entries)) + b"".join(struct.pack(order + "HHII", *e) for e in entries) + bytes(4)
    head = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "I", 8) + table
    return head.ljust(200, b"\0") + maker.ljust(312, b"\0") + picture


def sony_clip(groups=10, date=datetime(2024, 4, 8, 3, 5, 24)):
    """A file laid out like Sony's: header, footage, index. Returns (header, footage, index)."""
    footage, rtmd, frames = io.BytesIO(), [], []
    for _ in range(groups):
        for _ in range(12):
            rtmd.append((sony.HEADER + footage.tell(), 2560))
            footage.write(b"\0\x1c\1\0" + rnd.randbytes(2556))
        for n in range(12):
            start, size = footage.tell(), 0
            for _ in range(8):
                unit = rnd.randbytes(rnd.randint(5_000, 30_000) if n == 0 else rnd.randint(500, 8_000))
                footage.write(struct.pack(">I", len(unit)) + unit)
            size = footage.tell() - start
            frames.append((sony.HEADER + start, size))
    footage = footage.getvalue()
    footage += bytes(-len(footage) % CLUSTER)

    def track(kind, samples):
        n = len(samples)
        return box(b"trak", box(b"mdia", box(b"minf", box(
            b"stbl", box(b"stsd", bytes(4), struct.pack(">I", 1), box(kind, bytes(8))),
            box(b"stsz", bytes(4), struct.pack(">II", 0, n), struct.pack(f">{n}I", *(s for _, s in samples))),
            box(b"stsc", bytes(4), struct.pack(">IIII", 1, 1, 1, 1)),
            box(b"stco", bytes(4), struct.pack(">I", n), struct.pack(f">{n}I", *(o for o, _ in samples)))))))
    index = box(b"moov", mvhd(date), track(b"avc1", frames), track(b"rtmd", rtmd)) + box(b"meta", bytes(2000))
    header = box(b"ftyp", b"XAVC", bytes(16)) + box(b"uuid", bytes(140))
    header += box(b"free", bytes(sony.HEADER - 16 - len(header) - 8))
    header += struct.pack(">I4sQ", 1, b"mdat", 16 + len(footage))
    return header, footage, index


def exfat_boot(heap_sectors, cluster):
    boot = bytearray(512)
    boot[:11] = b"\xeb\x76\x90EXFAT   "
    struct.pack_into("<I", boot, 88, heap_sectors)
    boot[109] = (cluster // 512).bit_length() - 1
    return bytes(boot)


def exfat_entry(name, cluster, size, deleted=False):
    text = name.encode("utf-16-le")
    parts = [text[i:i + 30] for i in range(0, len(text), 30)]
    live = 0 if deleted else 0x80
    when = struct.pack("<HH", 3 << 11 | 5 << 5 | 12, 44 << 9 | 4 << 5 | 8)
    main = bytes([5 | live, 1 + len(parts)]) + bytes(6) + when + when + bytes(16)
    info = struct.pack("<BBBBHHQII", 0x40 | live, 3, 0, len(name), 0, 0, size, 0, cluster) + struct.pack("<Q", size)
    return main + info + b"".join((bytes([0x41 | live, 0]) + p).ljust(32, b"\0") for p in parts)


class CardTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def scan(self, *pieces, size=40 * MB):
        """Make a card from (position, data) pieces, over old random data, and scan it."""
        path = os.path.join(self.folder, "card.img")
        with open(path, "wb") as f:
            f.write(rnd.randbytes(size))
            for pos, data in pieces:
                f.seek(pos)
                f.write(data)
        self.card = Card(path)
        self.addCleanup(self.card.close)
        return scanner.scan(self.card)

    def saved(self, result):
        """Save everything and return {path: bytes}."""
        out = os.path.join(self.folder, "out")
        scanner.save(self.card, result.items, out)
        found = {}
        for folder, _, files in os.walk(out):
            for name in files:
                path = os.path.join(folder, name)
                with open(path, "rb") as f:
                    found[os.path.relpath(path, out)] = f.read()
        return found


class Formats(CardTest):
    def test_every_format_comes_back_identical(self):
        files = [jpg(), png(), mp4(), mp4(b"qt  "), mp4(index_first=True), avi(), mts(), raw(),
                 raw(b"NIKON CORPORATION\0", ">")]
        found = self.saved(self.scan(*((n * 4 * MB + CLUSTER, f) for n, f in enumerate(files))))
        for n, f in enumerate(files):
            self.assertIn(f, found.values(), f"file {n}")
        self.assertEqual(len(found), len(files))
        self.assertEqual({os.path.splitext(p)[1] for p in found}, {".jpg", ".png", ".mp4", ".mov", ".avi", ".mts", ".arw", ".nef"})

    def test_cut_off_photo_is_marked_damaged(self):
        result = self.scan((MB, jpg()[:30_000] + b"\xff\x01" + bytes(5000)))
        self.assertEqual([i.status for i in result.items], [formats.DAMAGED])
        self.assertTrue(all(p.startswith("damaged/") for p in self.saved(result)))

    def test_random_and_tiny_cards(self):
        self.assertEqual(self.scan().items, [])
        self.assertEqual(self.scan((0, b"\xff\xd8\xff\xe1"), size=4).items, [])

    def test_dates(self):
        result = self.scan((MB, jpg()), (2 * MB, mp4()))
        self.assertEqual([i.date for i in result.items], [datetime(2025, 1, 2, 3, 4, 5), datetime(2024, 4, 8, 3, 5, 24)])


class Sony(CardTest):
    def check(self, layout, **kwargs):
        """layout(header, footage, index) returns card pieces; the whole file must come back."""
        header, footage, index = sony_clip()
        result = self.scan(*layout(header, footage, index), **kwargs)
        found = self.saved(result)
        self.assertEqual([i.status for i in result.items], [formats.WHOLE])
        self.assertEqual(list(found.values()), [header + footage + index])
        self.assertEqual(result.items[0].date, datetime(2024, 4, 8, 3, 5, 24))

    def test_footage_in_one_run(self):
        self.check(lambda h, f, i: [(MB, i), (MB + CLUSTER, h), (8 * MB, f)])

    def test_footage_in_three_runs_out_of_order(self):
        a, b = 10 * CLUSTER, 21 * CLUSTER
        self.check(lambda h, f, i: [(MB, i), (MB + CLUSTER, h), (20 * MB, f[:a]), (28 * MB, f[a:b]), (8 * MB, f[b:])])

    def test_card_with_bigger_clusters(self):
        # The header shares its 256 KB cluster with the first footage.
        self.check(lambda h, f, i: [(MB, i), (MB + 2 * CLUSTER, h + f[:CLUSTER]), (12 * MB, f[CLUSTER:])])

    def test_partly_overwritten(self):
        header, footage, index = sony_clip()
        half = 12 * CLUSTER
        result = self.scan((MB, index), (MB + CLUSTER, header), (8 * MB, footage[:half]))
        self.assertEqual([i.status for i in result.items], [formats.DAMAGED])
        data = list(self.saved(result).values())[0]
        good = len(header) + half - 3 * CLUSTER
        self.assertEqual(data[:good], (header + footage)[:good])
        self.assertEqual(data[-len(index):], index)

    def test_overwritten_footage_is_counted_not_saved(self):
        header, _, index = sony_clip()
        result = self.scan((MB, index), (MB + CLUSTER, header))
        self.assertEqual((result.items, result.lost_videos), ([], 1))

    def test_two_clips_do_not_mix(self):
        one, two = sony_clip(), sony_clip(date=datetime(2024, 4, 8, 3, 9, 40))
        result = self.scan((MB, one[2]), (MB + CLUSTER, one[0]), (2 * MB, two[2]), (2 * MB + CLUSTER, two[0]),
                           (8 * MB, two[1]), (20 * MB, one[1]))
        self.assertCountEqual(self.saved(result).values(), [b"".join(one), b"".join(two)])

    def test_small_picture_becomes_the_preview(self):
        header, footage, index = sony_clip()
        result = self.scan((MB, jpg()), (MB + CLUSTER, index), (MB + 2 * CLUSTER, header), (8 * MB, footage))
        self.assertEqual(len(result.items), 1)
        self.assertEqual(result.items[0].preview.ext, "jpg")


class Names(CardTest):
    HEAP = 2048  # sectors, so cluster n starts at 1 MB + (n - 2) * 128 KB

    def at(self, cluster):
        return self.HEAP * 512 + (cluster - 2) * CLUSTER

    def test_exfat_names_and_full_size(self):
        photo, extra, video = jpg(), jpg(5000), mp4()
        listing = exfat_entry("DSC02596.JPG", 20, len(photo) + 700 + len(extra)) \
            + exfat_entry("a long name for a video clip.MP4", 40, len(video), deleted=True) \
            + exfat_entry("WRONG.JPG", 41, 1000)
        result = self.scan((0, exfat_boot(self.HEAP, CLUSTER)), (self.at(5), listing.ljust(CLUSTER, b"\0")),
                           (self.at(20), photo + bytes(700) + extra), (self.at(40), video))
        found = self.saved(result)
        self.assertEqual(set(found), {"DSC02596.JPG", "a long name for a video clip.MP4"})
        self.assertEqual(found["DSC02596.JPG"], photo + bytes(700) + extra)

    def test_fat32_names(self):
        boot = bytearray(512)
        boot[:3] = b"\xeb\x58\x90"
        boot[13], boot[16] = 128, 2  # 64 KB clusters, the most FAT32 allows
        struct.pack_into("<H", boot, 14, 48)
        struct.pack_into("<I", boot, 36, 1000)
        boot[82:90] = b"FAT32   "

        def short(name, cluster):
            return struct.pack("<11sB8xHHHHI", name, 0x20, cluster >> 16, 3 << 11, 44 << 9 | 4 << 5 | 8, cluster, 5)
        text = "holiday beach.jpg\0".encode("utf-16-le").ljust(52, b"\xff")
        long = b"".join(bytes([n + 1 | (0x40 if n == 1 else 0)]) + t[:10] + b"\x0f\0\0" + t[10:22] + b"\0\0" + t[22:26]
                        for n, t in ((1, text[26:]), (0, text[:26])))
        listing = short(b"GOPR0001MP4", 20) + long + short(b"HOLIDA~1JPG", 30)
        def at(cluster):
            return self.HEAP * 512 + (cluster - 2) * CLUSTER // 2
        result = self.scan((0, bytes(boot)), (at(5), listing.ljust(CLUSTER, b"\0")), (at(20), mp4()), (at(30), jpg()))
        self.assertEqual({i.filename for i in result.items}, {"GOPR0001.MP4", "holiday beach.jpg"})

    def test_unsafe_and_repeated_names(self):
        photos = [jpg(), jpg()]
        listing = exfat_entry("../x/IMG.JPG", 20, 5) + exfat_entry("../x/IMG.JPG", 30, 5)
        result = self.scan((0, exfat_boot(self.HEAP, CLUSTER)), (self.at(5), listing.ljust(CLUSTER, b"\0")),
                           (self.at(20), photos[0]), (self.at(30), photos[1]))
        self.assertEqual(set(self.saved(result)), {".._x_IMG.JPG", ".._x_IMG (2).JPG"})


class Saving(CardTest):
    def test_full_drive(self):
        result = self.scan((MB, jpg()))
        result.items[0].size = 10 ** 18
        with self.assertRaisesRegex(CardError, "almost full"):
            scanner.save(self.card, result.items, self.folder)

    def test_cancel_leaves_no_partial_file(self):
        result = self.scan((MB, mp4()))
        out = os.path.join(self.folder, "out")
        with self.assertRaises(scanner.Stopped):
            scanner.save(self.card, result.items, out, stopped=lambda: True)
        self.assertEqual(os.listdir(out), [])


if __name__ == "__main__":
    unittest.main()
