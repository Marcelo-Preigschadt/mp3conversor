#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
mkdir -p .runtime
if [[ ! -s .runtime/password ]]; then
  python -c 'import secrets; print(secrets.token_urlsafe(24))' > .runtime/password
fi
export APP_PASSWORD="$(cat .runtime/password)"
healthy() { curl -fsS --max-time 3 http://127.0.0.1:8000/healthz >/dev/null 2>&1; }
if healthy; then
  echo "MP3Conversor já iniciado. Porta 8000."
  exit 0
fi
if ! command -v ffmpeg >/dev/null; then
  # A imagem Bookworm do Codespaces pode incluir um repositório Yarn
  # independente com chave expirada. Instale apenas de Debian, sem
  # alterar as fontes globais nem desativar a verificação de assinatura.
  apt_options=()
  if [[ -f /etc/apt/sources.list.d/debian.sources ]]; then
    apt_options=(-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/debian.sources -o Dir::Etc::sourceparts=-)
  fi
  sudo apt-get "${apt_options[@]}" update
  sudo apt-get "${apt_options[@]}" install -y ffmpeg
fi
if ! command -v node >/dev/null && ! command -v deno >/dev/null; then
  echo "Runtime JavaScript ausente. Reconstrua o devcontainer." >&2
  exit 1
fi
if ! python -c 'import uvicorn, fastapi, yt_dlp' >/dev/null 2>&1; then
  python -m pip install -r requirements.txt
fi
if [[ -s .runtime/pid ]] && kill -0 "$(cat .runtime/pid)" 2>/dev/null; then
  if ps -p "$(cat .runtime/pid)" -o args= | grep -q 'uvicorn app:app'; then
    kill "$(cat .runtime/pid)" 2>/dev/null || true
    for _ in {1..20}; do
      kill -0 "$(cat .runtime/pid)" 2>/dev/null || break
      sleep .25
    done
  fi
fi
nohup python -m uvicorn app:app --host 0.0.0.0 --port 8000 --workers 1 > .runtime/server.log 2>&1 < /dev/null &
pid=$!
echo "$pid" > .runtime/pid
for _ in {1..60}; do
  if healthy; then
    echo "MP3Conversor iniciado. Porta 8000."
    exit 0
  fi
  if ! kill -0 "$pid" 2>/dev/null; then
    echo "Falha de inicialização. Consulte .runtime/server.log." >&2
    exit 1
  fi
  sleep 1
done
echo "O servidor não ficou saudável. Consulte .runtime/server.log." >&2
exit 1
