#!/usr/bin/env bash
# Удалить лабораторную VM.   devlab/destroy.sh [--all]
#   --all  дополнительно удаляет собранный selfhost-v2-dev.iso (официальный ISO не трогает).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

if qm status "$VMID" >/dev/null 2>&1; then
  if qm status "$VMID" | grep -q running; then
    qm stop "$VMID" || true
  fi
  qm destroy "$VMID" --destroy-unreferenced-disks 1
  echo "VM $VMID удалена"
else
  echo "VM $VMID не существует"
fi

if [[ "${1:-}" == "--all" ]]; then
  rm -f "$BUILD_ISO_PATH"
  echo "удалён $BUILD_ISO_PATH"
fi
