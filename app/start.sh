#!/usr/bin/env bash
# Start Early Detection of the Central American Locust with one command:  ./start.sh
# First run sets everything up; later runs just start the server.
set -e
cd "$(dirname "$0")"

# 1. Private Python environment for this project (created once)
if [ ! -d .venv ]; then
  echo "Setting up for the first time..."
  if ! python3 -m venv .venv 2>/dev/null; then
    echo "Installing Python's venv tool (you may be asked for your password)..."
    sudo apt install -y python3-venv python3-full
    python3 -m venv .venv
  fi
fi
PY=.venv/bin/python

# 2. Install or update packages whenever requirements.txt changes
if [ ! -f .venv/.installed ] || [ requirements.txt -nt .venv/.installed ]; then
  echo "Installing packages..."
  $PY -m pip install --quiet --upgrade pip
  if ! $PY -m pip install --quiet -r requirements.txt; then
    echo "Retrying without HEIC photo support..."
    grep -v pillow-heif requirements.txt | $PY -m pip install --quiet -r /dev/stdin
  fi
  touch .venv/.installed
fi

# 3. Settings file
if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env. Open it to add your reviewer emails and team code."
fi

# 4. Download sighting records the first time
if [ ! -f data/occurrences.geojson ]; then
  echo "Downloading GBIF and iNaturalist records (a few minutes)..."
  $PY fetch_occurrences.py
fi

# 5. Run
echo ""
echo "Early Detection of the Central American Locust is running at http://localhost:${PORT:-8000}"
echo "Press Ctrl+C to stop."
exec $PY server.py
