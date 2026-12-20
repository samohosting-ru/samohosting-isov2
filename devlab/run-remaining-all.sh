#!/usr/bin/env bash
# Последовательный прогон двух групп на увеличенном воркере VM 910:
#   1) disk-all — приложения, которые ранее не прошли из-за нехватки диска;
#   2) rest-all — остальные непроверенные/упавшие приложения, кроме шести
#      уже подтверждённых ошибок (fireshare, inventree, rauthy, jdownloader,
#      nodebb, pangolin).
# Параллельность 1, batch-size 1, лимит установки 60 минут, очистка после
# каждого приложения. Скрипт возобновляемый: уже записанные в results.jsonl
# приложения повторно не запускаются.
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEY="${ROOT_DIR}/devlab/keys/devlab_ed25519"
IP="192.168.1.228"
VMID="910"

run_list() {
  local name="$1"
  local out="${ROOT_DIR}/devlab/out/${name}"
  local apps="${out}/apps.txt"
  local results="${out}/results.jsonl"
  mkdir -p "${out}"
  printf '%s [%s] старт\n' "$(date -u +%FT%TZ)" "${name}" >> "${out}/runner.log"

  while true; do
    local before=0
    [[ -f "${results}" ]] && before="$(wc -l < "${results}")"
    local remaining
    remaining="$(python3 - "${apps}" "${results}" <<'PY'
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
      printf '%s [%s] DONE: все приложения проверены\n' \
        "$(date -u +%FT%TZ)" "${name}" >> "${out}/runner.log"
      return 0
    fi

    printf '%s [%s] remaining: %s\n' "$(date -u +%FT%TZ)" "${name}" \
      "${remaining}" >> "${out}/runner.log"
    python3 "${ROOT_DIR}/devlab/app-sweep.py" \
      --ip "${IP}" \
      --key "${KEY}" \
      --vmid "${VMID}" \
      --deploy \
      --out "${out}" \
      --out-file "${results}" \
      --apps "${remaining}" \
      --batch-size 1 \
      --timeout 4200 \
      --install-timeout 3600 \
      --parallel 1 \
      --batch-log "${out}/batch.log" \
      --no-final-sync >> "${out}/run.out" 2>&1
    local rc=$?

    local after=0
    [[ -f "${results}" ]] && after="$(wc -l < "${results}")"
    if (( after <= before )); then
      printf '%s [%s] STALLED rc=%s (нет новых результатов), нужен разбор\n' \
        "$(date -u +%FT%TZ)" "${name}" "${rc}" >> "${out}/runner.log"
      return 1
    fi
    printf '%s [%s] app-sweep rc=%s, результатов: %s\n' \
      "$(date -u +%FT%TZ)" "${name}" "${rc}" "${after}" >> "${out}/runner.log"
  done
}

cd "${ROOT_DIR}" || exit 1
run_list disk-all || exit 1
run_list rest-all || exit 1
printf '%s ALL DONE\n' "$(date -u +%FT%TZ)" >> "${ROOT_DIR}/devlab/out/disk-all/runner.log"
