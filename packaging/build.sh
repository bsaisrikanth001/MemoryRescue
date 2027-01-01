#!/bin/sh
# Build dist/MemoryRescue.app and a zip of it. Needs: pip install pyinstaller
set -e
cd "$(dirname "$0")/.."
python3 -m PyInstaller --noconfirm --windowed --name MemoryRescue --icon packaging/icon.icns \
  --osx-bundle-identifier io.github.bsaisrikanth001.memoryrescue memoryrescue/__main__.py
version=$(python3 -c "import memoryrescue; print(memoryrescue.__version__)")
plutil -replace CFBundleShortVersionString -string "$version" dist/MemoryRescue.app/Contents/Info.plist
plutil -insert NSRemovableVolumesUsageDescription -string \
  "MemoryRescue reads your memory card to find lost photos and videos." dist/MemoryRescue.app/Contents/Info.plist
# Changing Info.plist breaks the signature, so sign again (ad hoc, without a developer account).
codesign --force --deep --sign - dist/MemoryRescue.app
codesign --verify --deep dist/MemoryRescue.app
ditto -c -k --keepParent dist/MemoryRescue.app "dist/MemoryRescue-$version-$(uname -m).zip"
ls dist
