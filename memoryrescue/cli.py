"""Command line version: scan a card or image and save everything found."""
import argparse
import os
import sys
from collections import Counter

from . import card, scanner


def show(stage, fraction, found):
    print(f"\r{stage}: {100 * fraction:5.1f}%", end="", flush=True)


def copy(source, dest):
    """Copy a card to an image file, for cards that are failing."""
    with open(dest, "xb") as out:
        for pos in range(0, len(source), card.MB):
            out.write(source[pos:pos + card.MB])
            show("Copying", pos / len(source), 0)
    print(f"\nSaved {dest}" + (f" ({source.bad} unreadable sectors)" if source.bad else ""))


def main():
    p = argparse.ArgumentParser(prog="memoryrescue", description=__doc__)
    p.add_argument("source", help="a card (/dev/diskN) or an image file")
    p.add_argument("dest", help="folder for recovered files, or the image file with --copy")
    p.add_argument("--copy", action="store_true", help="only copy the card to an image file")
    p.add_argument("--list", action="store_true", help="only list what was found")
    args = p.parse_args()
    try:
        if args.source.startswith("/dev/"):
            if card.is_on_card(os.path.dirname(os.path.abspath(args.dest)), args.source):
                raise card.CardError("The destination is on the card you are recovering. Choose another drive.")
            card.unmount(args.source)
            source = card.Card(card.open_with_permission(args.source))
        else:
            source = card.Card(args.source)
        if args.copy:
            return copy(source, args.dest)
        result = scanner.scan(source, show)
        print()
        if args.list:
            for i in result.items:
                print(f"{i.status:8} {i.size / 1e6:9.1f} MB  {i.date or '':19}  {i.filename}")
        else:
            scanner.save(source, result.items, args.dest, show)
            print()
        for (ext, status), n in sorted(Counter((i.ext, i.status) for i in result.items).items()):
            print(f"  {n:5d} {ext} {status}")
        if result.lost_videos:
            print(f"  {result.lost_videos:5d} videos whose footage was overwritten")
    except KeyboardInterrupt:
        sys.exit("\nStopped.")
    except (card.CardError, OSError) as e:
        sys.exit(f"\n{e}")


if __name__ == "__main__":
    main()
