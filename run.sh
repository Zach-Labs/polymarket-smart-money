#!/usr/bin/env bash
# Convenience launcher: sets up the venv if needed, then runs the dashboard.
set -e
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Creating virtualenv + installing deps..."
  python3 -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

case "${1:-serve}" in
  serve)    exec .venv/bin/python serve.py ;;
  snapshot) exec .venv/bin/python snapshot.py ;;
  *) echo "usage: ./run.sh [serve|snapshot]"; exit 1 ;;
esac
