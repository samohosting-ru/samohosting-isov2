#!/usr/bin/env bash
# Последовательный прогон оставшихся таймаут-приложений на VM 900.
# Параллельность 1, batch-size 1, лимит установки 60 минут, очистка после
# каждого приложения. Скрипт дозапускает только ещё не проверенные слаги
# (результат любого статуса в results.jsonl считается проверкой) и безопасен
# для повторного запуска после обрыва.
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${ROOT_DIR}/devlab/out/timeout-all"
APPS="${OUT}/apps.txt"
RESULTS="${OUT}/results.jsonl"
mkdir -p "${OUT}"

cd "${ROOT_DIR}" || exit 1
printf '%s старт прогона timeout-all\n' "$(date -u +%FT%TZ)" >> "${OUT}/runner.log"

while true; do
  before=0
  if [[ -f "${RESULTS}" ]]; then
    before="$(wc -l < "${RESULTS}")"
  fi
  remaining="$(python3 - "${APPS}" "${RESULTS}" <<'PY'
import json
import sys
from pathlib import Path

apps_path = Path(sys.argv[1])
results_path = Path(sys.argv[2])
done = set()
if results_path.is_file():
    for line in results_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            app = json.loads(line).get("app")
        except json.JSONDecodeError:
            continue
        if app:
            done.add(app)
apps = [line.strip() for line in apps_path.read_text(encoding="utf-8").splitlines()
        if line.strip()]
print(",".join(app for app in apps if app not in done))
PY
)"

  if [[ -z "${remaining}" ]]; then
    printf '%s DONE: все приложения из списка проверены\n' \
      "$(date -u +%FT%TZ)" >> "${OUT}/runner.log"
    break
  fi

  printf '%s remaining: %s\n' "$(date -u +%FT%TZ)" "${remaining}" \
    >> "${OUT}/runner.log"
  python3 "${ROOT_DIR}/devlab/app-sweep.py" \
    --ip 192.168.1.180 \
    --key "${ROOT_DIR}/devlab/keys/devlab_ed25519" \
    --vmid 900 \
    --deploy \
    --out "${OUT}" \
    --out-file "${RESULTS}" \
    --apps "${remaining}" \
    --batch-size 1 \
    --timeout 4200 \
    --install-timeout 3600 \
    --parallel 1 \
    --batch-log "${OUT}/batch.log" \
    --no-final-sync >> "${OUT}/run.out" 2>&1
  rc=$?

  after=0
  if [[ -f "${RESULTS}" ]]; then
    after="$(wc -l < "${RESULTS}")"
  fi
  if (( after <= before )); then
    printf '%s STALLED rc=%s (новых результатов нет), нужен ручной разбор\n' \
      "$(date -u +%FT%TZ)" "${rc}" >> "${OUT}/runner.log"
    exit 1
  fi
  printf '%s app-sweep завершился rc=%s, результатов: %s\n' \
    "$(date -u +%FT%TZ)" "${rc}" "${after}" >> "${OUT}/runner.log"
done
