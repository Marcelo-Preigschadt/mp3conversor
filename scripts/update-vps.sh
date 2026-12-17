#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
git pull --ff-only origin main
# O perfil HTTPS é ativado pela VPS quando necessário.
if [[ "${USE_HTTPS:-0}" == 1 ]]; then
  docker compose --profile https up -d --build
else
  docker compose up -d --build
fi
docker compose ps
