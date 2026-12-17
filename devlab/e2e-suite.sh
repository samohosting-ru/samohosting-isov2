#!/usr/bin/env bash
# Оркестратор автоматического E2E без участия AI:
#   base   — чистая установка ISO + PVE + firstboot/TUI (devlab/run.sh --force)
#   preset — ожидание и проверка базового пресета (devlab/e2e-preset.sh)
#   apps   — пакетный прогон приложений (devlab/app-sweep.sh --all ...)
#   all    — base + preset + apps
#
# Примеры:
#   bash devlab/e2e-suite.sh --stage base
#   bash devlab/e2e-suite.sh --stage preset   # VM уже установлена
#   bash devlab/e2e-suite.sh --stage apps --batch-size 3 --timeout 600
#   bash devlab/e2e-suite.sh --stage all
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
STAGE="all"; BATCH_SIZE=3; APP_TIMEOUT=600
while [[ $# -gt 0 ]]; do
  case "$1" in
    --stage) STAGE="${2:?}"; shift 2 ;;
    --batch-size) BATCH_SIZE="${2:?}"; shift 2 ;;
    --timeout) APP_TIMEOUT="${2:?}"; shift 2 ;;
    *) echo "неизвестный аргумент: $1" >&2; exit 2 ;;
  esac
done
run_base() {
  echo "=== E2E BASE: чистая установка ISO ==="
  bash "$DEVLAB_DIR/run.sh" --force
}
run_preset() {
  echo "=== E2E PRESET: базовый пресет ==="
  bash "$DEVLAB_DIR/e2e-preset.sh"
}
run_apps() {
  echo "=== E2E APPS: все CT-приложения (и VM с --include-vms) ==="
  bash "$DEVLAB_DIR/app-sweep.sh" --deploy --all --include-vms \
    --batch-size "$BATCH_SIZE" --timeout "$APP_TIMEOUT" --resume
}
case "$STAGE" in
  base) run_base ;;
  preset) run_preset ;;
  apps) run_apps ;;
  all) run_base; run_preset; run_apps ;;
  *) echo "stage: base | preset | apps | all" >&2; exit 2 ;;
esac
