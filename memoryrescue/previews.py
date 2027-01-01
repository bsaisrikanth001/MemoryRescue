"""Small preview pictures, made with tools that come with macOS."""
import os
import subprocess
import tempfile

from .card import MB
from .scanner import chunks

WIDTH = 96


def make(card, item):
    """Return PNG data for an item, or None if it has no preview."""
    source = item.preview or item
    if source.kind == "Sound" or source.ext in ("avi", "mts"):
        return None
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, f"item.{source.ext}")
        with open(path, "xb") as f:
            if source.kind == "Photo":
                for offset, data in chunks(card, source):
                    f.seek(offset)
                    f.write(data)
            else:  # the start of a video and its end, where the index usually is, are enough
                for offset, data in chunks(card, source, 16 * MB):
                    f.seek(offset)
                    f.write(data)
                tail = max(source.size - 2 * MB, 0)
                if len(source.parts) == 1 and source.size > 16 * MB:
                    f.seek(tail)
                    f.write(card[source.start + tail:source.start + source.size])
        if source.kind == "Photo":
            result = os.path.join(folder, "preview.png")
            command = ["sips", "-s", "format", "png", "-Z", str(WIDTH), path, "--out", result]
        else:
            result = path + ".png"
            command = ["qlmanage", "-t", "-s", str(WIDTH), "-o", folder, path]
        try:
            subprocess.run(command, capture_output=True, timeout=20)
            with open(result, "rb") as f:
                return f.read()
        except (OSError, subprocess.TimeoutExpired):
            return None
