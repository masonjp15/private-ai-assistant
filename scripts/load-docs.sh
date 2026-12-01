#!/usr/bin/env bash
# Uploads every .md, .txt and .pdf in a folder, then rebuilds the vector index.
# Usage: scripts/load-docs.sh [folder]   (default: sample-docs)
set -euo pipefail
cd "$(dirname "$0")/.."
folder="${1:-sample-docs}"
set -a; source .env; set +a
api="http://localhost:8000"

echo "Waiting for the API..."
until curl -sf "$api/health" > /dev/null; do sleep 2; done

shopt -s nullglob
files=("$folder"/*.md "$folder"/*.txt "$folder"/*.pdf)
if (( ${#files[@]} == 0 )); then
  echo "No .md, .txt or .pdf files in $folder" >&2
  exit 1
fi
for f in "${files[@]}"; do
  curl -sf -X POST "$api/admin/upload" -H "x-admin-key: $ADMIN_KEY" -F "file=@$f"; echo
done

echo "Building the index..."
curl -sf -X POST "$api/admin/ingest" -H "x-admin-key: $ADMIN_KEY"; echo
