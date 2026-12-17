#!/usr/bin/env bash
# Автоматический E2E-прогон приложений на лабораторной VM (по умолчанию VM 900).
#
# Ставит приложения батчами через install.py, проверяет статус и чистит
# созданные тестовые CT/VM, чтобы не упираться в диск и VMID-пул.
#
# Примеры:
#   bash devlab/app-sweep.sh --deploy --apps alpine-cinny,alpine-redlib,memos
#   bash devlab/app-sweep.sh --deploy --all --batch-size 3 --timeout 900
#   bash devlab/app-sweep.sh --group network --batch-size 3
#
# Результаты: devlab/out/app-sweep-results.jsonl и batch-N.log.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
ensure_lab_ip || { echo "не нашёл лабораторную VM ($LAB_FQDN, MAC $LAB_MAC)" >&2; exit 1; }
exec python3 "$DEVLAB_DIR/app-sweep.py" \
  --ip "$LAB_IP" --key "$SSH_KEY" --vmid "$VMID" --out "$OUT_DIR" "$@"
