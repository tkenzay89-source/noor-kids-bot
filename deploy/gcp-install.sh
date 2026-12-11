#!/usr/bin/env bash
# Noor Kids botini Google Cloud bepul serveriga (e2-micro, Ubuntu) o'rnatadi.
# Ishga tushirish (repo papkasi ichida):  sudo bash deploy/gcp-install.sh
# Qayta ishga tushirsangiz, mavjud .env va tokenlar saqlanib qoladi.
set -euo pipefail

cd "$(dirname "$0")/.."
APP_DIR=$(pwd)
echo "== Noor Kids bot o'rnatilmoqda: $APP_DIR =="

# 1) Swap: e2-micro'da 1 GB RAM bor, video montaji uchun 2 GB qo'shimcha xotira.
if ! swapon --show | grep -q /swapfile; then
  echo "== 2 GB swap yaratilmoqda =="
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q /swapfile /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

# 2) Docker
if ! command -v docker >/dev/null; then
  echo "== Docker o'rnatilmoqda (2-3 daqiqa) =="
  apt-get update -qq
  apt-get install -y -qq docker.io docker-compose-v2 >/dev/null
  systemctl enable --now docker
fi

mkdir -p data
chmod 700 data

# 3) .env: kalitlarni so'raymiz (ekranda ko'rinmaydi).
ask() {  # ask VAR "savol" [default] [secret]
  local var=$1 prompt=$2 def=${3:-} secret=${4:-} val
  if [[ -n $secret ]]; then read -rsp "$prompt: " val; echo; else read -rp "$prompt${def:+ [$def]}: " val; fi
  printf '%s=%s\n' "$var" "${val:-$def}" >> .env
}
if [[ ! -f .env ]]; then
  echo
  echo "== Kalitlarni kiriting (nusxalab qo'ying, Enter bosing). Maxfiy kalitlar ekranda ko'rinmaydi =="
  cp .env.example .env.tmpl
  : > .env
  ask TELEGRAM_BOT_TOKEN "Telegram bot token" "" secret
  ask GEMINI_API_KEY "Gemini (Google AI Studio) kaliti" "" secret
  ask ELEVENLABS_API_KEY "ElevenLabs kaliti" "" secret
  ask ELEVENLABS_VOICE_ID "ElevenLabs ovoz ID (Voice ID)" ""
  # Qolgan sozlamalar namunadagidek.
  grep -vE '^(TELEGRAM_BOT_TOKEN|GEMINI_API_KEY|ELEVENLABS_API_KEY|ELEVENLABS_VOICE_ID)=' .env.tmpl \
    | grep -E '^[A-Z_]+=' >> .env
  rm .env.tmpl
  chmod 600 .env
  echo "✅ .env saqlandi"
fi

# 4) YouTube ruxsati
if [[ ! -f data/youtube_token.json ]]; then
  if [[ ! -f data/client_secret.json ]]; then
    echo
    echo "== Google Cloud'dan yuklangan client_secret JSON faylining ichini to'liq nusxalab qo'ying,"
    echo "   so'ng Enter va Ctrl+D bosing =="
    cat > data/client_secret.json
    chmod 600 data/client_secret.json
  fi
  echo "== Docker image yig'ilmoqda (birinchi marta 3-5 daqiqa) =="
  docker compose build -q
  docker compose run --rm bot python scripts/get_youtube_token.py \
    /app/data/client_secret.json /app/data/youtube_token.json --console
fi

# 5) Ishga tushirish
docker compose up -d --build
echo
echo "✅ Bot ishga tushdi! Telegram'da botingizga /start yozing: birinchi yozgan odam bot egasi bo'ladi."
echo "   Loglar: sudo docker compose -f $APP_DIR/docker-compose.yml logs -f"
