#!/bin/bash
# Bootstrap консольного wizard Proxmox Selfhosting Edition на обычном PVE-хосте
# (установленном из стандартного ISO Proxmox VE).
#
# Использование:
#   curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash
#
# После первого запуска wizard доступен командой `start-samohosting`,
# удаление Wizard и служебных файлов установщика — командой `remove-samohosting`.
set -euo pipefail

REPO_RAW="${SELFHOST_REPO_RAW:-https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main}"
DIR=/opt/samohosting_installer
CFG=/etc/samohosting_installer
STATE=/var/lib/samohosting_installer

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Запустите от root" >&2
  exit 1
fi
for cmd in pct pvesm pveam curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || {
    echo "Не найдена команда $cmd — это не PVE-хост Proxmox VE" >&2
    exit 1
  }
done

fetch() { # url dest
  local url="$1" dest="$2" tmp
  tmp="${dest}.new.$$"
  if ! curl -fsSL --connect-timeout 10 --retry 2 -o "$tmp" "$url"; then
    rm -f "$tmp"
    echo "Не удалось скачать $url" >&2
    exit 1
  fi
  mv -f "$tmp" "$dest"
}

install -d -m 755 "$DIR" "$CFG" "$STATE" "$STATE/logs" /usr/local/bin

echo "== загрузка start-samohosting auto-installer =="
fetch "$REPO_RAW/dist/wizard-tui.py"        "$DIR/wizard-tui.py"
fetch "$REPO_RAW/dist/install-engine.py"    "$DIR/install.py"
fetch "$REPO_RAW/dist/run-wizard.sh"        "$DIR/run-wizard.sh"
fetch "$REPO_RAW/dist/start-samohosting.sh" /usr/local/bin/start-samohosting
fetch "$REPO_RAW/dist/remove-samohosting.sh" /usr/local/bin/remove-samohosting
fetch "$REPO_RAW/dist/presets.toml"         "$DIR/presets.toml"
fetch "$REPO_RAW/dist/catalog.json"         "$STATE/catalog.json"
chmod 755 "$DIR/wizard-tui.py" "$DIR/install.py" "$DIR/run-wizard.sh" \
          /usr/local/bin/start-samohosting /usr/local/bin/remove-samohosting
# Убираем старые имена команды, если они остались от предыдущих версий.
rm -f /usr/local/bin/start-install /usr/local/bin/samohosting-wizard

write_if_missing() {
  [[ -f "$1" ]] || printf '%s\n' "$2" >"$1"
}
write_if_missing "$CFG/presets.url" "$REPO_RAW/dist/presets.toml"
write_if_missing "$CFG/tui.url"     "$REPO_RAW/dist/wizard-tui.py"
write_if_missing "$CFG/engine.url"  "$REPO_RAW/dist/install-engine.py"
write_if_missing "$CFG/catalog.url" "$REPO_RAW/dist/catalog.json"
write_if_missing "$CFG/ip.base"     "200"
DOMAIN="$(hostname -d 2>/dev/null || true)"
[[ -n "$DOMAIN" ]] || DOMAIN="home.arpa"
write_if_missing "$CFG/domain" "$DOMAIN"
for f in "$CFG/presets.url" "$CFG/tui.url" "$CFG/engine.url" "$CFG/catalog.url"; do
  chmod 644 "$f" 2>/dev/null || true
done
chmod 755 /usr/local/bin/start-samohosting

# Кириллический шрифт для консоли (если он есть в системе).
FONT=/usr/share/consolefonts/CyrSlav-Terminus32x16.psf.gz
[[ -f "$FONT" ]] || FONT=/usr/share/consolefonts/CyrSlav-Terminus16.psf.gz
if [[ -f "$FONT" ]]; then
  write_if_missing "$CFG/console-font" "$FONT"
fi

cat >/etc/systemd/system/selfhost-wizard-tui.service <<'UNIT'
[Unit]
Description=Proxmox Selfhosting Edition — console wizard
After=systemd-user-sessions.service network-online.target
Wants=network-online.target
Conflicts=getty@tty1.service
Before=getty@tty1.service

[Service]
Type=simple
Environment=TERM=linux-16color
Environment=SELFHOST_SERVICE=1
ExecStartPre=-/bin/sh -c 'f=$$(cat /etc/samohosting_installer/console-font 2>/dev/null); [ -n "$$f" ] && setfont -C /dev/tty1 "$$f" 2>/dev/null || true'
ExecStart=/bin/bash /opt/samohosting_installer/run-wizard.sh
StandardInput=tty
StandardOutput=tty
TTYPath=/dev/tty1
TTYReset=yes
TTYVHangup=yes
TTYVTDisallocate=yes
Restart=on-failure
RestartSec=2
ExecStartPost=/bin/sh -c 'chvt 1 2>/dev/null || true'

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
# Wizard не включаем в автозагрузку и НЕ запускаем здесь: пользователь сам
# выполнит start-samohosting в своём терминале (SSH/Web GUI Shell) и увидит TUI.
systemctl enable getty@tty1.service >/dev/null 2>&1 || true
systemctl disable selfhost-wizard-tui.service >/dev/null 2>&1 || true

echo
echo "Wizard установлен."
echo "Запуск из PVE shell: start-samohosting"
echo "Удаление Wizard и файлов установщика: remove-samohosting"
