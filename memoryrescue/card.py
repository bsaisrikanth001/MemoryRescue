"""Finding memory cards and reading them. Nothing in this project ever writes to a card."""
import errno
import fcntl
import glob
import os
import plistlib
import re
import socket
import stat
import struct
import subprocess
import threading

SECTOR = 512
MB = 1024 * 1024
DKIOCGETBLOCKSIZE, DKIOCGETBLOCKCOUNT = 0x40046418, 0x40086419  # from <sys/disk.h>


class CardError(Exception):
    """A problem to show to the user as it is."""


def diskutil(*args):
    return plistlib.loads(subprocess.run(["diskutil", *args], capture_output=True, check=True).stdout)


def list_cards():
    """Memory cards and external disks as (device, name, size). Hides the Mac's own drive."""
    cards = []
    for whole in diskutil("list", "-plist", "physical")["AllDisksAndPartitions"]:
        disk = whole["DeviceIdentifier"]
        info = diskutil("info", "-plist", disk)
        if info["Internal"] and not info["RemovableMedia"]:
            continue  # built-in SD slots count as internal, but are removable
        names = [p.get("VolumeName") for p in [whole, *whole.get("Partitions", [])]]
        names = [n for n in names if n and n != "EFI"]
        cards.append((f"/dev/{disk}", ", ".join(names) or info.get("MediaName") or "Untitled", info["Size"]))
    return cards


def whole_disk(device):
    m = re.fullmatch(r"/dev/r?(disk\d+)", device)
    if not m:
        raise CardError("Give the whole card, e.g. /dev/disk5 (find it with: diskutil list)")
    return m.group(1)


def is_on_card(folder, device):
    dev = os.stat(folder).st_dev
    disk = whole_disk(device)
    return any(os.stat(p).st_rdev == dev for p in glob.glob(f"/dev/{disk}") + glob.glob(f"/dev/{disk}s*"))


def unmount(device):
    """Unmount the card so macOS can't write to it while we read."""
    r = subprocess.run(["diskutil", "unmountDisk", whole_disk(device)], capture_output=True, text=True)
    if r.returncode:
        raise CardError(f"Could not unmount the card. Close any files open on it.\n{r.stderr.strip()}")


def open_with_permission(device):
    """Open a card read-only through macOS's own permission prompt. Returns a file descriptor."""
    ours, theirs = socket.socketpair()
    proc = subprocess.Popen(["/usr/libexec/authopen", "-stdoutpipe", "-o", str(os.O_RDONLY),
                             f"/dev/r{whole_disk(device)}"],
                            stdout=theirs, stderr=subprocess.PIPE, text=True)
    theirs.close()
    _, fds, _, _ = socket.recv_fds(ours, 1024, 1)
    ours.close()
    error = proc.communicate()[1].strip()
    if not fds:
        raise CardError("Could not read the card: permission was not given, or macOS blocked it. If you "
                        "allowed it, turn on this app in System Settings > Privacy & Security > "
                        f"Full Disk Access, then try again.\n{error}")
    return fds[0]


class Card:
    """Read-only view of a card or image file that can be sliced like bytes."""

    def __init__(self, source):
        """source is a path, or the descriptor of an already opened card."""
        if isinstance(source, int):
            self.fd = source
        else:
            if source.startswith("/dev/"):
                source = f"/dev/r{whole_disk(source)}"
            self.fd = os.open(source, os.O_RDONLY)
        if stat.S_ISREG(os.fstat(self.fd).st_mode):
            self.size = os.fstat(self.fd).st_size
        else:
            block = struct.unpack("I", fcntl.ioctl(self.fd, DKIOCGETBLOCKSIZE, bytes(4)))[0]
            count = struct.unpack("Q", fcntl.ioctl(self.fd, DKIOCGETBLOCKCOUNT, bytes(8)))[0]
            self.size = block * count
        self.cache = {}
        self.lock = threading.Lock()
        self.bad = 0  # unreadable sectors

    def close(self):
        with self.lock:
            os.close(self.fd)
            self.fd = -1

    def __len__(self):
        return self.size

    def block(self, n):
        """Return the nth megabyte, filling unreadable sectors with zeros."""
        with self.lock:
            data = self.cache.get(n)
            if data is None:
                pos, want = n * MB, min(MB, self.size - n * MB)
                try:
                    data = os.pread(self.fd, want, pos)
                except OSError as e:
                    if e.errno != errno.EIO:
                        raise
                    data = b"".join(self.sector(p) for p in range(pos, pos + want, SECTOR))
                if len(data) != want:
                    raise CardError("The card stopped responding. Was it removed?")
                if len(self.cache) >= 32:
                    del self.cache[next(iter(self.cache))]
                self.cache[n] = data
            return data

    def sector(self, pos):
        try:
            return os.pread(self.fd, SECTOR, pos)
        except OSError as e:
            if e.errno != errno.EIO:
                raise
            self.bad += 1
            return bytes(SECTOR)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self.block(key // MB)[key % MB]
        start, stop = key.start, min(key.stop, self.size)
        if start >= stop:
            return b""
        first, last = start // MB, (stop - 1) // MB
        if first == last:
            return self.block(first)[start - first * MB:stop - first * MB:key.step]
        data = b"".join(self.block(n) for n in range(first, last + 1))
        return data[start - first * MB:stop - first * MB:key.step]
