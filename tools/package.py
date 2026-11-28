"""Build the two downloads of Reel Studio Flow, with only the app itself (no footage, reels, songs, notes or logs):

    python tools/package.py            ->  ../Reel-Studio-Flow-Windows.zip   and   ../Reel-Studio-Flow-Mac.zip
    (no spaces: GitHub Release download links stay the same for every new version)

Windows: unzip, double-click "Set up Reel Studio Flow.bat" once, then "Reel Studio Flow" on the Desktop.
Mac:     unzip, double-click "Reel Studio Flow.app" (the first time: right-click > Open). It runs the set-up first
         if needed, then starts the app in a Terminal window and opens the browser.
"""
import io, os, sys, time, zipfile

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.dirname(APP)
NAME = 'Reel Studio Flow'
FILES = ['studio.py', 'studio.html', 'flow.py', 'fontfind.py', 'carousel.html', 'carousel_engine.py', 'carousel_templates.py',
         'carousel_templates_pro.py', 'carousel_templates_systems.py', 'carousel_templates_variants.py', 'carousel_templates_wave2.py',
         'requirements.txt', 'README.md', '.gitattributes', 'fonts/InstrumentSerif-Regular.ttf', 'fonts/InstrumentSerif-Italic.ttf', 'fonts/OFL.txt',
         'setup/setup-windows.ps1', 'setup/setup-mac.sh', 'setup/reel-studio.ico', 'setup/reel-studio-256.png',
         'tools/contact_sheets.py', 'tools/make_template.py', 'tools/make_reel.py', 'tools/reel_mcp.py', 'tools/flow_mcp.py',
         'tools/sort_footage.py', 'tools/song_template.py', 'tools/package.py']
WIN = ['Start Reel Studio Flow.bat', 'Set up Reel Studio Flow.bat']
MAC = ['Start Reel Studio Flow.command', 'Set up Reel Studio Flow.command']
EXEC = ('.command', '.sh')

START_WIN = """Reel Studio Flow for Windows 10/11
==================================

1. Double-click  "Set up Reel Studio Flow.bat"  (once).
   It checks Python and FFmpeg, offers to install what's missing (it asks first), and puts
   "Reel Studio Flow" on your Desktop and in the Start menu.
2. Start it from the Desktop. Your browser opens http://localhost:8790. Keep the black window open while you work.
3. In the editor, the Steps on the right lead the way: your footage folder -> reels you'd like to copy -> create.

Claude does the sorting and building through your own Claude Code, on your Claude plan (no API key).
If Claude Code isn't installed: https://claude.com/claude-code - then sign in once (the app has a button for it).
Your videos never leave your computer and are never moved.
"""
START_MAC = """Reel Studio Flow for macOS
==========================

1. Double-click  "Reel Studio Flow.app".
   The first time macOS may say it's from an unidentified developer: right-click the app > Open > Open.
   The first start runs the set-up in a Terminal window: it checks Homebrew, Python and FFmpeg and installs what's
   missing (it asks first). If Homebrew isn't there, it tells you how to get it (one command from https://brew.sh).
2. After that, the app opens Terminal (keep that window open while you work) and your browser at http://localhost:8790.
3. In the editor, the Steps on the right lead the way: your footage folder -> reels you'd like to copy -> create.

Tip: drag "Reel Studio Flow.app" to your Dock. Keep it inside this folder, next to the other files.

Claude does the sorting and building through your own Claude Code, on your Claude plan (no API key).
If Claude Code isn't installed: https://claude.com/claude-code - then sign in once (the app has a button for it).
Your videos never leave your computer and are never moved.
"""
LAUNCH = """#!/bin/bash
# Reel Studio Flow.app: set up once, then start the app in a Terminal window (its log; close it to stop).
APP="$(cd "$(dirname "$0")/../../.." && pwd)"
chmod +x "$APP/Start Reel Studio Flow.command" "$APP/Set up Reel Studio Flow.command" "$APP/setup/setup-mac.sh" 2>/dev/null
xattr -dr com.apple.quarantine "$APP" 2>/dev/null
if [ ! -x "$APP/.venv/bin/python" ]; then
  open -a Terminal "$APP/Set up Reel Studio Flow.command"
  exit 0
fi
if curl -s -m 2 http://localhost:8790/api/version >/dev/null 2>&1; then
  open "http://localhost:8790/"
else
  open -a Terminal "$APP/Start Reel Studio Flow.command"
fi
"""
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Reel Studio Flow</string>
  <key>CFBundleDisplayName</key><string>Reel Studio Flow</string>
  <key>CFBundleIdentifier</key><string>local.reelstudio.flow</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Reel Studio Flow</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>10.13</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""


def add(z, arc, data, exe=False, unix=False):
    zi = zipfile.ZipInfo(arc, time.localtime()[:6])
    zi.compress_type = zipfile.ZIP_DEFLATED
    if unix:
        zi.create_system = 3                                   # so macOS keeps the "can run" bit
        zi.external_attr = ((0o100755 if exe else 0o100644) << 16)
    z.writestr(zi, data)


def lf(b):
    return b.replace(b'\r\n', b'\n')


def icns():
    try:
        from PIL import Image
        im = Image.open(os.path.join(APP, 'setup', 'reel-studio-256.png')).convert('RGBA').resize((512, 512), Image.LANCZOS)
        b = io.BytesIO(); im.save(b, 'ICNS'); return b.getvalue()
    except Exception as e:
        print('  (no app icon:', e, ')')
        return None


def build(kind):
    path = os.path.join(OUT, f'Reel-Studio-Flow-{kind}.zip')
    unix = kind == 'Mac'
    with zipfile.ZipFile(path, 'w') as z:
        for f in FILES + (MAC if unix else WIN):
            data = open(os.path.join(APP, f), 'rb').read()
            if unix and f.endswith(EXEC):
                data = lf(data)
            add(z, f'{NAME}/{f}', data, exe=f.endswith(EXEC), unix=unix)
        if unix:
            add(z, f'{NAME}/START HERE.txt', START_MAC.encode('utf-8'), unix=True)
            base = f'{NAME}/{NAME}.app/Contents'
            add(z, f'{base}/Info.plist', PLIST.encode('utf-8'), unix=True)
            add(z, f'{base}/MacOS/{NAME}', LAUNCH.encode('utf-8'), exe=True, unix=True)
            ic = icns()
            if ic:
                add(z, f'{base}/Resources/AppIcon.icns', ic, unix=True)
        else:
            add(z, f'{NAME}/START HERE.txt', START_WIN.replace('\n', '\r\n').encode('utf-8'))
    print(f'{kind}: {path}  ({os.path.getsize(path) / 1e6:.1f} MB)')
    return path


if __name__ == '__main__':
    missing = [f for f in FILES + WIN + MAC if not os.path.exists(os.path.join(APP, f))]
    if missing:
        sys.exit('Missing: ' + ', '.join(missing))
    build('Windows')
    build('Mac')
