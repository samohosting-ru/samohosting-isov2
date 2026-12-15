#!/usr/bin/env bash
# Залить код в лабораторную VM и перезапустить сервис — без пересборки ISO.
#   bash devlab/push.sh                    # по умолчанию payload/ → /opt/samohosting_installer/app
#   bash devlab/push.sh wizard/            # любой каталог
#   APP_UNIT= ... APP_DEST= ... HEALTH_URL= ... bash devlab/push.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

SRC="${1:-${ROOT_DIR}/payload/}"
DEST="${APP_DEST:-/opt/samohosting_installer/app}"
UNIT="${APP_UNIT:-selfhost-wizard.service}"
HEALTH="${HEALTH_URL:-}"

[[ -d "$SRC" ]] || { echo "нет каталога $SRC" >&2; exit 1; }
# Копируем содержимое каталога, а не сам каталог: "src/" → "dest/".
SRC="${SRC%/}/"

SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null)

ensure_lab_ip || { echo "не нашёл лабораторную VM ($LAB_FQDN, MAC $LAB_MAC)" >&2; exit 1; }
echo "sync $SRC → $LAB_IP:$DEST"
ssh "${SSH_OPTS[@]}" "root@$LAB_IP" "mkdir -p '$(dirname "$DEST")'"
rsync -az --delete -e "ssh ${SSH_OPTS[*]}" "$SRC" "root@${LAB_IP}:${DEST}/"

echo "перезапуск ${UNIT}"
ssh "${SSH_OPTS[@]}" "root@$LAB_IP" "
  systemctl daemon-reload
  if systemctl list-unit-files '$UNIT' >/dev/null 2>&1; then
    systemctl restart '$UNIT'
    systemctl is-active '$UNIT'
  else
    echo 'юнит $UNIT ещё не установлен — только код'
  fi
"

if [[ -z "$HEALTH" ]]; then
  echo "health: не задан (HEALTH_URL), пропуск"
elif curl -fsS -m 5 "$HEALTH" >/dev/null 2>&1; then
  echo "health ok: $HEALTH"
else
  echo "health: $HEALTH не отвечает" >&2
fi
