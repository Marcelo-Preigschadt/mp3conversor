#!/usr/bin/env bash
# Initial provisioning on a fresh Ubuntu 24.04 LTS VPS.
# Run via SSH from the cloned repository. Does not expose the service publicly.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "$(id -u)" == 0 ]]; then
  echo "Execute como usuário SSH normal com sudo (ex.: ubuntu)." >&2
  exit 1
fi
. /etc/os-release
if [[ "${ID:-}" != ubuntu || "${VERSION_ID:-}" != '24.04' ]]; then
  echo "Este bootstrap foi preparado para Ubuntu 24.04 LTS." >&2
  exit 1
fi
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2 git curl python3
sudo systemctl enable --now docker
if [[ ! -f .env ]]; then
  umask 077
  python3 - <<'PY'
from pathlib import Path
import secrets
path = Path('.env')
with path.open('x') as file:
    file.write('APP_PASSWORD=' + secrets.token_urlsafe(32) + '\nDOMAIN=\nCOMPOSE_PROFILES=\nJOB_TTL_SECONDS=86400\nDISK_RESERVE_MB=512\nMAX_ACTIVE=4\nPROCESS_TIMEOUT_SECONDS=0\n')
path.chmod(0o600)
PY
fi
sudo docker compose up -d --build
for (( i=0; i<90; i++ )); do
  if curl -fsS --max-time 3 http://127.0.0.1:8080/healthz; then
    printf '\nMP3Conversor iniciado.\n'
    echo 'Usuário: lista. Senha: consulte o arquivo .env no servidor, sem compartilhá-lo.'
    echo 'Acesse através de um túnel SSH na porta 8080 ou configure HTTPS conforme README.md.'
    exit 0
  fi
  sleep 2
done
sudo docker compose ps
sudo docker compose logs --tail 40 app
exit 1
