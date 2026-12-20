#!/bin/bash
# Обновляет TUI/движок/каталог из URL (если доступны) и запускает TUI.
# При недоступности URL используется вшитая в ISO копия.
set -u
DIR=/opt/samohosting_installer
CFG=/etc/samohosting_installer
STATE=/var/lib/samohosting_installer
LOG=/var/log/samohosting_installer-update.log
mkdir -p "$STATE"
# Сбрасываем прошлый state TUI до обновления/запуска, чтобы тесты и внешние
# наблюдатели не приняли старый экран за новый процесс.
rm -f /run/selfhost-tui.state
log() { echo "$(date -Is) $*" >>"$LOG" 2>/dev/null || true; }

fetch() { # url dest
  local url="$1"
  local dest="$2"
  local tmp="${dest}.new.$$"
  [ -n "$url" ] || return 1
  # Короткие таймауты и до двух попыток; файлы качаются параллельно, чтобы
  # офлайн-старт TUI не ждал сеть слишком долго и не терял файл из-за сбоя.
  local i
  for i in 1 2; do
    if curl -fsSL --retry 3 --retry-all-errors --retry-delay 2 \
         --connect-timeout 3 --max-time 15 "$url" -o "$tmp" 2>/dev/null; then
      case "$dest" in
        *.py)
          /usr/bin/python3 -m py_compile "$tmp" 2>/dev/null || { rm -f "$tmp"; log "invalid python: $url"; return 1; } ;;
        *.json)
          /usr/bin/python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$tmp" 2>/dev/null || { rm -f "$tmp"; log "invalid json: $url"; return 1; } ;;
      esac
      mv -f "$tmp" "$dest"
      log "updated $dest from $url"
      return 0
    fi
    rm -f "$tmp"
    [ "$i" = 1 ] && sleep 1
  done
  log "update failed: $url"
  return 1
}

fetch "$(cat "$CFG/tui.url" 2>/dev/null)" "$DIR/wizard-tui.py" & p_tui=$!
fetch "$(cat "$CFG/engine.url" 2>/dev/null)" "$DIR/install.py" & p_engine=$!
fetch "$(cat "$CFG/catalog.url" 2>/dev/null)" "$STATE/catalog.json" & p_catalog=$!
wait "$p_tui" 2>/dev/null || true
wait "$p_engine" 2>/dev/null || true
wait "$p_catalog" 2>/dev/null || true

setup_console() {
  # Для запуска на физической/виртуальной VGA-консоли (tty1, не SSH/Web Shell):
  # подключаем 16 цветов, кириллический шрифт и палитру макета (#FFFF00 / #797272).
  local ttydev font palette candidate
  ttydev="$(tty 2>/dev/null || true)"
  [[ "$ttydev" == /dev/tty[0-9]* ]] || return 0

  if infocmp linux-16color >/dev/null 2>&1; then
    export TERM=linux-16color
  fi

  font="$(cat "$CFG/console-font" 2>/dev/null || true)"
  if [[ -z "$font" || ! -f "$font" ]]; then
    for candidate in \
      /usr/share/consolefonts/CyrSlav-Terminus32x16.psf.gz \
      /usr/share/consolefonts/CyrSlav-Terminus16.psf.gz; do
      if [[ -f "$candidate" ]]; then
        font="$candidate"
        break
      fi
    done
  fi
  if [[ -n "$font" && -f "$font" ]] && command -v setfont >/dev/null 2>&1; then
    setfont -C "$ttydev" "$font" 2>/dev/null || true
  fi

  if command -v setvtrgb >/dev/null 2>&1; then
    palette="$(mktemp /tmp/selfhost-palette.XXXXXX 2>/dev/null || true)"
    if [[ -n "$palette" ]] && /usr/bin/python3 - "$palette" <<'PY' 2>/dev/null
import sys
try:
    red = list(map(int, open("/sys/module/vt/parameters/default_red").read().strip().split(",")))
    grn = list(map(int, open("/sys/module/vt/parameters/default_grn").read().strip().split(",")))
    blu = list(map(int, open("/sys/module/vt/parameters/default_blu").read().strip().split(",")))
    colors = list(zip(red, grn, blu))
    if len(colors) < 16:
        raise ValueError("short palette")
    colors[3] = (255, 255, 0)        # жёлтый фон выделения / обычный жёлтый
    colors[8] = (0x79, 0x72, 0x72)   # серый #797272
    colors[11] = (255, 255, 0)       # яркий жёлтый #FFFF00
except Exception:
    sys.exit(1)
open(sys.argv[1], "w").write(
    "\n".join(f"#{r:02X}{g:02X}{b:02X}" for r, g, b in colors) + "\n")
PY
    then
      setvtrgb "$palette" >/dev/null 2>&1 || true
    fi
    rm -f "$palette"
  fi
}

setup_console
exec /usr/bin/python3 "$DIR/wizard-tui.py"
