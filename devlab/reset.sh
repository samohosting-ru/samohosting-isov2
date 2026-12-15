#!/usr/bin/env bash
# Откатить лабораторную VM к снапшоту golden и дождаться SSH.
# Типичный цикл: reset.sh (10 c) → push.sh (3 c) → тест.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

if ! qm listsnapshot "$VMID" 2>/dev/null | grep -qw golden; then
  echo "снапшота golden нет — сначала bash devlab/base.sh" >&2
  exit 1
fi

if qm status "$VMID" | grep -q running; then
  qm stop "$VMID"
fi

qm rollback "$VMID" golden
qm start "$VMID"

for ((i = 0; i < SSH_TIMEOUT; i += 2)); do
  if [[ -n "${LAB_IP:-}" ]] && ssh -i "$SSH_KEY" -o BatchMode=yes \
       -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
       -o ConnectTimeout=3 "root@$LAB_IP" true 2>/dev/null; then
    echo "VM $VMID на golden, SSH доступен (${LAB_IP})"
    exit 0
  fi
  find_lab_ip >/dev/null 2>&1 || true
  sleep 2
done

echo "VM поднялась, но SSH не ответил за ${SSH_TIMEOUT}s" >&2
exit 1
