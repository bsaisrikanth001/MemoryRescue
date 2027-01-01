<img src="packaging/icon.png" width="96" alt="">

# MemoryRescue

Free, open-source app for Mac that recovers photos and videos from formatted memory cards.

- **Look before you save.** Scan the card, see previews with dates and sizes, and save only what you want.
- **Rejoins split Sony videos.** Sony cameras store each XAVC video in separate pieces, so tools that expect
  whole files recover clips that won't play. MemoryRescue puts the pieces back together and checks the
  position of every frame.
- **Original file names**, such as `C0012.MP4`, when the card still has them.
- **Never writes to your card.** Everything runs on your Mac, and nothing is uploaded.

## If you just lost files

**Stop using the card.** Formatting usually leaves your files in place until something overwrites them.
If the card has a lock switch, lock it. If macOS offers to initialize the card, choose **Ignore**.

## Install

1. Download the zip for your Mac from [Releases](../../releases/latest): `arm64` for Apple silicon
   (M1 and later), `x86_64` for Intel.
2. Unzip it and move **MemoryRescue** to Applications.
3. Open it. The app isn't signed with a paid Apple developer account, so macOS blocks it the first time.
   Go to **System Settings > Privacy & Security**, scroll down and click **Open Anyway**.

Or run it from source with Python 3.9 or later from [python.org](https://www.python.org/downloads/macos/):

    git clone https://github.com/bsaisrikanth001/MemoryRescue.git
    cd MemoryRescue
    python3 -m memoryrescue

## Use

1. Choose your card and click **Scan**. macOS asks for permission to read it. A 64 GB card takes roughly
   10 to 25 minutes, depending on the card and reader.
2. Filter by type or date, and tick the files you want.
3. Click **Save Selected** and choose a folder on your Mac or another drive, not on the card.
4. Open a few files to check them before you use the card again.

If macOS won't let the app read the card, turn on MemoryRescue (or Terminal, when running from source) in
**System Settings > Privacy & Security > Full Disk Access**.

### Command line

    python3 -m memoryrescue.cli /dev/disk5 recovered          # save everything found
    python3 -m memoryrescue.cli /dev/disk5 recovered --list   # only list it
    python3 -m memoryrescue.cli /dev/disk5 card.img --copy    # copy a failing card, then scan card.img

Find the card's name with `diskutil list`.

## What it recovers

| Type | Formats |
|---|---|
| Video | MP4, MOV, 3GP, AVI, MTS (AVCHD) |
| Photo | JPG, HEIC/HIF, PNG, and RAW: ARW, NEF, CR2, CR3, DNG |
| Sound | WAV |

Developed by recovering a real formatted card from a Sony A7 IV. NEF, CR2 and CR3 have not been tested with
real camera files yet: reports are welcome.

## Limits

- Overwritten files are gone. So is everything after a full "overwrite" format.
- Only Sony XAVC videos are rejoined. Videos that other cameras split into pieces may be marked
  **Damaged** or **Check it opens**, and play only partly.
- Names come back only from FAT32 and exFAT cards, and only if the folder listing survived.
- Dates come from the camera's clock, so a wrong clock gives a wrong date.
- There is no guarantee. For valuable data on a failing card, consider a professional service.
  [PhotoRec](https://www.cgsecurity.org/wiki/PhotoRec) is another good free tool, with many more formats.

## Contributing

Bug reports are welcome, especially with the camera model and what went wrong. Please don't upload private
photos or card images. Run the tests with:

    python3 -m unittest discover -s tests

Build the app with `pip install pyinstaller`, then `packaging/build.sh`.

## License

[GPL-3.0](LICENSE). You may use, change and share MemoryRescue, but shared versions must stay open source
under the same license.
