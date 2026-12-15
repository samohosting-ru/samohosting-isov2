#!/usr/bin/env bash
# Полный прогон S0/S1: preflight → сборка ISO → VM → установка → проверки.
#   devlab/run.sh            — чистый прогон (VMID должен быть свободен)
#   devlab/run.sh --force    — снести предыдущую VM и начать заново
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

FORCE=0
[[ "${1:-}" == "--force" ]] && FORCE=1

if (( FORCE )); then
  "$DEVLAB_DIR/destroy.sh" || true
fi

"$DEVLAB_DIR/preflight.sh"
"$DEVLAB_DIR/build-iso.sh"
"$DEVLAB_DIR/create-vm.sh"

echo "== ждём завершения установки (power-off, до ${INSTALL_TIMEOUT}s) =="
START_TS="$(date +%s)"
SAW_RUNNING=0
MID_SHOT=0
PICKER_CONFIRMS=0
for ((i = 0; i < INSTALL_TIMEOUT; i += 5)); do
  st="$(qm status "$VMID" 2>/dev/null | awk '{print $2}' || echo missing)"
  [[ "$st" == running ]] && SAW_RUNNING=1
  # На экране подтверждения/выбора диска автоматически нажимаем «Продолжить»
  # (Enter). При одном диске достаточно одного Enter; при нескольких — второй
  # Enter после фиксации диска по умолчанию.
  if [[ "$st" == running ]] && (( i >= 20 && i % 10 == 0 && PICKER_CONFIRMS < 4 )); then
    if python3 "$DEVLAB_DIR/detect-picker.py" "$VMID" 2>/dev/null; then
      if (( PICKER_CONFIRMS == 0 )); then
        bash "$DEVLAB_DIR/screenshot.sh" picker-screen >/dev/null 2>&1 || true
      fi
      echo "  [экран подтверждения диска] нажимаю Продолжить (Enter)"
      qm sendkey "$VMID" ret >/dev/null 2>&1 || true
      PICKER_CONFIRMS=$((PICKER_CONFIRMS + 1))
      sleep 2
    fi
  fi
  if (( i == 90 && MID_SHOT == 0 )); then
    bash "$DEVLAB_DIR/screenshot.sh" install-progress >/dev/null 2>&1 || true
    MID_SHOT=1
  fi
  if (( SAW_RUNNING )) && [[ "$st" == stopped ]]; then
    break
  fi
  sleep 5
done

INSTALL_SECONDS=$(( $(date +%s) - START_TS ))
st="$(qm status "$VMID" 2>/dev/null | awk '{print $2}' || echo missing)"
if [[ "$st" != stopped ]]; then
  bash "$DEVLAB_DIR/screenshot.sh" install-failed >/dev/null 2>&1 || true
  echo "установка не завершилась power-off за ${INSTALL_TIMEOUT}s (статус: $st)" >&2
  echo "смотри снимок в $OUT_DIR и консоль: qm terminal $VMID" >&2
  exit 1
fi
if (( ! SAW_RUNNING )); then
  echo "VM $VMID ни разу не была running — проверь qm start и ISO" >&2
  exit 1
fi
echo "установка заняла ${INSTALL_SECONDS}s, VM выключилась сама"

echo "== переключаем загрузку на диск и стартуем установленную систему =="
qm set "$VMID" --boot order=scsi0
qm start "$VMID"

DEVLAB_INSTALL_SECONDS="$INSTALL_SECONDS" bash "$DEVLAB_DIR/assert.sh"
