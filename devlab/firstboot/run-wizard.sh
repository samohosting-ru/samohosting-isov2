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
    if curl -fsSL --connect-timeout 3 --max-time 8 "$url" -o "$tmp" 2>/dev/null; then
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
exec /usr/bin/python3 "$DIR/wizard-tui.py"
