#!/bin/bash
# macOS: double-click to start Reel Studio Flow (keep this window open while you work).
cd "$(dirname "$0")" || exit 1
if [ -x .venv/bin/python ]; then .venv/bin/python studio.py; else python3 studio.py; fi
