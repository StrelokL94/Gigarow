#!/usr/bin/env bash
# Gigarow launcher for macOS / Linux. First run installs everything (needs Python 3.10+).
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Creating environment and installing Polars + PySide6 (first time only)..."
  python3 -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -r requirements.txt
fi
exec .venv/bin/python Gigarow.py "$@"
