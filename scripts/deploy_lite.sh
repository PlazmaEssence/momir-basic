#!/bin/bash
# Run on your computer: scripts/deploy_lite.sh <ssh-host>
# Builds the card database here if needed, copies the committed code and data
# to ~/momir on the Pi, and (re)starts it. Settings on the Pi are kept.
# To get newly released cards: REFRESH=1 scripts/deploy_lite.sh <ssh-host>
set -euo pipefail

HOST="${1:?Usage: scripts/deploy_lite.sh <ssh-host>}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PYTHON="${PYTHON:-python3}"
[[ -x .venv/bin/python ]] && PYTHON="${PWD}/.venv/bin/python"

if [[ -n "${REFRESH:-}" || ! -e data/momir.sqlite3 ]]; then
  if [[ -n "${REFRESH:-}" || ! -e data/AtomicCards.json.gz ]]; then
    "$PYTHON" -c 'from app import build_db; build_db.download_atomic_cards(); build_db.download_set_list()'
  fi
  "$PYTHON" -m app.build_db
fi

[[ -z "$(git status --porcelain)" ]] || echo "Note: uncommitted changes are not deployed."
VERSION="$(git rev-parse --short HEAD)"
echo "==> Copying $VERSION to $HOST"
git archive HEAD app lite printsvc upload scripts data output |
  ssh "$HOST" "mkdir -p ~/momir && tar -x -C ~/momir && echo $VERSION > ~/momir/VERSION"

files=(momir.sqlite3)
[[ -e data/tokens.json ]] && files+=(tokens.json)
for f in "${files[@]}"; do
  # Copy then rename, so a running app never sees half a file.
  scp -q "data/$f" "$HOST:momir/data/$f.new"
  ssh "$HOST" "mv ~/momir/data/$f.new ~/momir/data/$f"
done

echo "==> Installing"
ssh "$HOST" "sudo bash ~/momir/scripts/setup_lite.sh"
