#!/usr/bin/env bash
# Режим base: один раз поставить VM с ISO и зафиксировать снапшот golden.
# Дальше итерации идут через reset.sh + push.sh, без пересборки ISO.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

if ! qm status "$VMID" >/dev/null 2>&1; then
  echo "VM $VMID нет — ставлю с нуля (build ISO + install, ~3–4 мин)"
  "$DEVLAB_DIR/run.sh" --force
fi

if qm listsnapshot "$VMID" 2>/dev/null | grep -qw golden; then
  if [[ "${1:-}" == "--refresh" ]]; then
    qm delsnapshot "$VMID" golden
    echo "старый golden удалён (--refresh)"
  else
    echo "снапшот golden уже существует (обновить: base.sh --refresh)"
    exit 0
  fi
fi

qm snapshot "$VMID" golden --description "база S1: PVE установлен, firstboot выполнен" --vmstate 0
echo "создан снапшот golden"

echo
echo "дальше:"
echo "  bash devlab/reset.sh          # откатить VM к golden"
echo "  bash devlab/push.sh <src>     # залить код и перезапустить сервис"
