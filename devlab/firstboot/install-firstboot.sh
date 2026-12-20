#!/usr/bin/env bash
# First-boot hook: запускается пакетом proxmox-first-boot один раз после установки.
# Контракт devlab: оставить маркер + отчёт и поднять консольный wizard на tty1.
# Ограничение ассистента: файл ≤ 1 MiB, должен начинаться с shebang.
set -euo pipefail

MARKER=/root/selfhost-firstboot.done
REPORT=/root/selfhost-firstboot.report
LOG=/var/log/selfhost-firstboot.log
STATE_DIR=/var/lib/samohosting_installer
BACKUP_DIR="$STATE_DIR/backup"

mkdir -p "$(dirname "$LOG")"
exec >>"$LOG" 2>&1
echo "=== $(date -Is) firstboot start on $(hostname -f) ==="

if [[ -e "$MARKER" ]]; then
  echo "маркер уже есть — повторный запуск пропущен"
  exit 0
fi

# --- Репозитории -------------------------------------------------------------
# ISO ставит enterprise-репозитории, которые без подписки отдают 401 и ломают apt.
# Домашняя сборка переключается на pve-no-subscription. Если появится подписка —
# enterprise можно вернуть вручную; это осознанное решение, а не ошибка.
SOURCES=/etc/apt/sources.list.d

mkdir -p "$BACKUP_DIR"
backup_once() { # исходный файл имя-копии
  local src="$1" name="$2"
  [[ -f "$src" ]] || return 0
  [[ -e "$BACKUP_DIR/$name" ]] && return 0
  cp -a "$src" "$BACKUP_DIR/$name"
}
backup_once "$SOURCES/pve-enterprise.sources" pve-enterprise.sources
backup_once "$SOURCES/ceph.sources" ceph.sources

disable_repo() {
  local f="$1"
  [[ -f "$f" ]] || return 0
  if grep -q '^Enabled:' "$f"; then
    sed -i 's/^Enabled:.*/Enabled: false/' "$f"
  else
    # deb822: пустая строка открыла бы новый stanza и сломала apt,
    # поэтому добавляем только перевод строки, если его нет.
    [[ -n "$(tail -c1 "$f")" ]] && printf '\n' >>"$f"
    printf 'Enabled: false\n' >>"$f"
  fi
}

disable_repo "$SOURCES/pve-enterprise.sources"
disable_repo "$SOURCES/ceph.sources"

if ! grep -rqs 'Components:.*pve-no-subscription' "$SOURCES" 2>/dev/null; then
  cat >"$SOURCES/pve-no-subscription.sources" <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
EOF
  : >"$BACKUP_DIR/pve-no-subscription.created"
fi

# --- Кириллица на консоли ----------------------------------------------------
# Стандартный Lat15 не содержит кириллицы, а 8x16 на 1280x800 выглядит мелко.
# Берём Terminus 16x32 (вдвое крупнее), с откатом на 8x16, если его нет.
CONSOLE_FONT=/usr/share/consolefonts/CyrSlav-Terminus32x16.psf.gz
CONSOLE_SIZE="16x32"
if [[ ! -f "$CONSOLE_FONT" ]]; then
  CONSOLE_FONT=/usr/share/consolefonts/CyrSlav-Terminus16.psf.gz
  CONSOLE_SIZE="8x16"
fi
if [[ -f "$CONSOLE_FONT" ]]; then
  if [[ -f /etc/default/console-setup ]]; then
    backup_once /etc/default/console-setup console-setup
    sed -i \
      -e 's/^CODESET=.*/CODESET="CyrSlav"/' \
      -e 's/^FONTFACE=.*/FONTFACE="Terminus"/' \
      -e "s/^FONTSIZE=.*/FONTSIZE=\"$CONSOLE_SIZE\"/" \
      /etc/default/console-setup
  fi
  setupcon --force >/dev/null 2>&1 || true
  mkdir -p /etc/samohosting_installer
  printf '%s\n' "$CONSOLE_FONT" >/etc/samohosting_installer/console-font
else
  echo "шрифт для консоли не найден — кириллица может не отображаться"
fi

# --- Консольный wizard на tty1 ------------------------------------------------
# Заменяем стандартный getty@tty1 (welcome + login Proxmox) на наш полноэкранный TUI.
# Аварийный вход остаётся: Ctrl+Alt+F2..F6 (getty поднимается systemd по требованию)
# и SSH.
install -d /opt/samohosting_installer
install -d /etc/samohosting_installer
install -d /var/lib/samohosting_installer
cat >/opt/samohosting_installer/wizard-tui.py <<'PYEOF'
@WIZARD_TUI_PY@
PYEOF
chmod +x /opt/samohosting_installer/wizard-tui.py

# Встроенная копия пресетов: fallback, если GitHub/кэш недоступны.
# Канонический файл — catalog/presets.toml в репозитории проекта.
cat >/opt/samohosting_installer/presets.toml <<'PRESETS'
# Пресеты Proxmox Samohosting Edition (встроенная копия).
version = 1

[[preset]]
id = "samohosting-home"
name = "Домашняя лаборатория by samohosting.ru"
pitch = "Стартовый набор от samohosting.ru: медиа, файлы и SMB-папка, магазин приложений, Docker-стеки, офисные документы, дашборд и торренты."
min_ram_gb = 8
recommended_ram_gb = 16
min_cores = 4
min_disk_gb = 128
apps = ["uptimekuma", "jellyfin", "runtipi", "dockge", "samba", "nextexplorer", "onlyoffice", "qbittorrent", "dashy"]

[[preset]]
id = "starter-lab"
name = "Домашняя лаборатория"
pitch = "Базовый набор: DNS и блокировка рекламы, фото, медиа, мониторинг и дашборд."
min_ram_gb = 8
recommended_ram_gb = 16
min_cores = 4
min_disk_gb = 128
apps = ["adguard", "immich", "jellyfin", "uptimekuma", "homepage"]

[[preset]]
id = "media"
name = "Медиа-сервер"
pitch = "Кино и сериалы: Jellyfin, автоматика *arr и торрент-клиент."
min_ram_gb = 8
recommended_ram_gb = 16
min_cores = 4
min_disk_gb = 256
apps = ["jellyfin", "sonarr", "radarr", "prowlarr", "bazarr", "qbittorrent", "jellyseerr"]

[[preset]]
id = "developer"
name = "Разработчик"
pitch = "Git-сервер, удалённая разработка, база данных и мониторинг."
min_ram_gb = 8
recommended_ram_gb = 16
min_cores = 4
min_disk_gb = 100
apps = ["forgejo", "coder", "postgresql", "grafana"]
PRESETS

# Встроенный снапшот каталога: fallback, если catalog_url недоступен.
# Канонический файл — catalog/snapshot/catalog.json (генерируется catalog/build.py).
cat >/var/lib/samohosting_installer/catalog.json <<'CATALOG'
@CATALOG_JSON@
CATALOG

cat >/opt/samohosting_installer/install.py <<'ENGINE'
@ENGINE_PY@
ENGINE
chmod +x /opt/samohosting_installer/install.py

# Ссылка на актуальные пресеты. Если файла нет — ставим дефолт; локальная правка
# /etc/samohosting_installer/presets.url сохраняется.
if [[ ! -f /etc/samohosting_installer/presets.url ]]; then
  printf '%s\n' \
    "@PRESETS_URL@" \
    >/etc/samohosting_installer/presets.url
fi

# База пула статических адресов для контейнеров (из build.toml [stack].ip_base).
if [[ ! -f /etc/samohosting_installer/ip.base ]]; then
  printf '%s\n' "@IP_BASE@" >/etc/samohosting_installer/ip.base
fi
if [[ ! -f /etc/samohosting_installer/domain ]]; then
  printf '%s\n' "@DOMAIN@" >/etc/samohosting_installer/domain
fi

# Откуда лаунчер и движок берут свежие файлы. Локальная правка файлов сохраняется:
# при миграции достаточно заменить ссылки и пересобрать ISO (или поправить .url).
write_url() {
  [[ -f "$1" ]] || printf '%s\n' "$2" >"$1"
}
write_url /etc/samohosting_installer/tui.url "@WIZARD_TUI_URL@"
write_url /etc/samohosting_installer/engine.url "@ENGINE_URL@"
write_url /etc/samohosting_installer/catalog.url "@CATALOG_URL@"

cat >/opt/samohosting_installer/run-wizard.sh <<'LAUNCHER'
@LAUNCHER_SH@
LAUNCHER
chmod +x /opt/samohosting_installer/run-wizard.sh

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

cat >/usr/local/bin/start-samohosting <<'WIZCMD'
@WIZARD_CMD_SH@
WIZCMD
chmod 755 /usr/local/bin/start-samohosting
cat >/usr/local/bin/remove-samohosting <<'REMSH'
@REMOVE_SAMOHOSTING_SH@
REMSH
chmod 755 /usr/local/bin/remove-samohosting
rm -f /usr/local/bin/start-install /usr/local/bin/samohosting-wizard

systemctl daemon-reload
# Штатный вход на tty1 остаётся; wizard не включаем в автозагрузку — он
# запускается только здесь, при первой установке, или вручную: start-samohosting.
systemctl enable getty@tty1.service >/dev/null 2>&1 || true
systemctl disable selfhost-wizard-tui.service >/dev/null 2>&1 || true
systemctl start selfhost-wizard-tui.service

{
  echo "time: $(date -Is)"
  echo "fqdn: $(hostname -f)"
  echo "kernel: $(uname -r)"
  echo "pve: $(pveversion)"
  echo "--- disks ---"
  lsblk -o NAME,SIZE,TYPE,MOUNTPOINT
  echo "--- root fs ---"
  df -h /
  echo "--- storages ---"
  pvesm status || true
  echo "--- apt repos ---"
  grep -Rhs -e '^URIs:' -e '^Components:' -e '^Enabled:' "$SOURCES"/*.sources 2>/dev/null || true
} >"$REPORT"

date -Is >"$MARKER"
echo "=== $(date -Is) firstboot done ==="
