#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p .runtime
if [[ ! -s .runtime/password ]]; then
  python -c 'import secrets; print(secrets.token_urlsafe(24))' > .runtime/password
fi
export APP_PASSWORD="$(cat .runtime/password)"
if [[ -s .runtime/pid ]] && kill -0 "$(cat .runtime/pid)" 2>/dev/null; then
  echo "MP3Conversor já iniciado. Porta 8000."
else
  nohup python -m uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1 > .runtime/server.log 2>&1 < /dev/null &
  echo "$!" > .runtime/pid
  echo "MP3Conversor iniciado. Abra a porta 8000 em PORTS."
fi
echo "Usuário: lista. Senha: cat .runtime/password"
