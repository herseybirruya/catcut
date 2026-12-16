#!/bin/bash
# Double-click this file in Finder to start CatCut (macOS).
cd "$(dirname "$0")" || exit 1
exec python3 start.py
