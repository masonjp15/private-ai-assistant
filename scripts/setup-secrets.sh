#!/usr/bin/env bash
# Creates .env and the SeaweedFS S3 config with random secrets.
# Safe to re-run: refuses to overwrite existing files.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -f .env || -f infra/seaweedfs/s3.json ]]; then
  echo ".env or infra/seaweedfs/s3.json already exists. Delete them first to regenerate." >&2
  exit 1
fi

cp .env.example .env
cp infra/seaweedfs/s3.json.example infra/seaweedfs/s3.json

for key in S3_SECRET_KEY ADMIN_KEY API_KEY WEBUI_SECRET_KEY GRAFANA_PASSWORD; do
  perl -pi -e "s|^${key}=.*|${key}=$(openssl rand -hex 24)|" .env
done
access=$(openssl rand -hex 12)
secret=$(grep '^S3_SECRET_KEY=' .env | cut -d= -f2)
perl -pi -e "s|^S3_ACCESS_KEY=.*|S3_ACCESS_KEY=${access}|" .env
perl -pi -e "s|change-me-access|${access}|; s|change-me-secret|${secret}|" infra/seaweedfs/s3.json

if grep -q change-me .env infra/seaweedfs/s3.json; then
  echo "Some placeholders were not replaced. Check .env and s3.json." >&2
  exit 1
fi
echo "Created .env and infra/seaweedfs/s3.json with random secrets (both are gitignored)."
