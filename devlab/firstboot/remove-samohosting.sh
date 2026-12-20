#!/bin/bash
# Удаление Wizard и файлов установщика Proxmox Selfhosting Edition с PVE-хоста.
#
# Удаляет только служебные файлы установщика/Wizard. Контейнеры, VM, их диски,
# данные и рабочие сервисы остаются на месте. Хост-сервис SMB-шары
# (selfhost-smb-mount.service), его скрипт, лог и учётные данные сохраняются,
# как и общая папка /mnt/credentials с файлом паролей/IP для nextExplorer.
#
# Использование:
#   remove-samohosting            — показать план и спросить подтверждение
#   remove-samohosting --yes      — удалить без вопроса
#   remove-samohosting --dry-run  — только показать, что будет удалено
set -euo pipefail

DRY_RUN=0
ASSUME_YES=0
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY_RUN=1 ;;
    -y|--yes) ASSUME_YES=1 ;;
    -h|--help)
      sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "Неизвестный аргумент: $arg (см. --help)" >&2
      exit 2
      ;;
  esac
done

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Запустите от root" >&2
  exit 1
fi

DIR=/opt/samohosting_installer
CFG=/etc/samohosting_installer
STATE=/var/lib/samohosting_installer
SMB_CREDS="$CFG/smb-share.credentials"
SMB_UNIT=/etc/systemd/system/selfhost-smb-mount.service
SMB_SCRIPT=/usr/local/sbin/selfhost-smb-mount.sh
WIZARD_UNIT=/etc/systemd/system/selfhost-wizard-tui.service
SELF=/usr/local/bin/remove-samohosting

say() { printf '  %s\n' "$*"; }
act() { say "$*"; }

# Не даём удалить установщик посреди активной установки/отмены.
if [[ -f "$STATE/install-state.json" ]] && command -v python3 >/dev/null 2>&1; then
  if python3 - "$STATE/install-state.json" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(1)
if not data.get("running"):
    raise SystemExit(1)
pid = data.get("pid")
try:
    cmd = open(f"/proc/{int(pid)}/cmdline", "rb").read()
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if b"install.py" in cmd else 1)
PY
  then
    echo "Установка ещё выполняется (движок install.py жив). Дождитесь завершения или отмените её, затем повторите." >&2
    exit 1
  fi
fi

KEEP_SMB_CREDS=0
if [[ -f "$SMB_CREDS" ]] && { [[ -e "$SMB_UNIT" ]] || [[ -e "$SMB_SCRIPT" ]]; }; then
  KEEP_SMB_CREDS=1
fi

if [[ "$DRY_RUN" != "1" && "$ASSUME_YES" != "1" ]]; then
  if [[ -t 0 ]]; then
    printf 'Удалить Wizard и служебные файлы установщика с хоста?\n'
    printf 'Контейнеры, VM, данные и рабочие сервисы останутся.\n'
    printf 'Продолжить? [y/N]: '
    read -r answer || true
    case "${answer:-}" in
      y|Y|yes|YES|д|Д|да|ДА) ;;
      *) echo "Отменено."; exit 0 ;;
    esac
  else
    echo "Нет терминала для подтверждения. Запустите с --yes или --dry-run." >&2
    exit 2
  fi
fi

echo "== Удаление Wizard Proxmox Selfhosting Edition =="
if [[ "$DRY_RUN" == "1" ]]; then
  echo "Режим --dry-run: изменения не вносятся."
fi

# 1. Останавливаем Wizard (только его сервис/процессы).
if [[ "$DRY_RUN" == "1" ]]; then
  act "будет остановлен сервис selfhost-wizard-tui.service (если запущен)"
else
  systemctl stop selfhost-wizard-tui.service >/dev/null 2>&1 || true
  systemctl disable selfhost-wizard-tui.service >/dev/null 2>&1 || true
  pkill -TERM -f '/opt/samohosting_installer/wizard-tui.py' 2>/dev/null || true
  sleep 1
  pkill -KILL -f '/opt/samohosting_installer/wizard-tui.py' 2>/dev/null || true
  pkill -TERM -f '/opt/samohosting_installer/run-wizard.sh' 2>/dev/null || true
  act "остановлен сервис selfhost-wizard-tui.service"
fi

# 2. Возвращаем штатные настройки apt и консоли только для установки из нашего
# ISO (firstboot-хук менял их и сохраняет бэкапы/маркер). При установке Wizard
# через start-install.sh на обычном PVE эти файлы не трогались.
ISO_INSTALL=0
if [[ -e /root/selfhost-firstboot.done || -e /root/selfhost-firstboot.report \
      || -d "$STATE/backup" ]]; then
  ISO_INSTALL=1
fi

restore_file() { # backup-name target
  local src="$STATE/backup/$1" dst="$2"
  if [[ -f "$src" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      act "восстановить $dst из резервной копии"
    else
      install -D -m 644 "$src" "$dst"
      act "восстановлен $dst"
    fi
    return 0
  fi
  return 1
}

if [[ "$ISO_INSTALL" == "1" ]]; then
  for name in pve-enterprise.sources ceph.sources; do
    dst="/etc/apt/sources.list.d/$name"
    if ! restore_file "$name" "$dst" && [[ -f "$dst" ]] \
        && grep -q '^Enabled: false$' "$dst"; then
      if [[ "$DRY_RUN" == "1" ]]; then
        act "убрать строку Enabled: false из $dst"
      else
        sed -i '/^Enabled: false$/d' "$dst"
        act "восстановлен $dst"
      fi
    fi
  done

  NO_SUB=/etc/apt/sources.list.d/pve-no-subscription.sources
  REMOVE_NO_SUB=0
  if [[ -f "$NO_SUB" ]]; then
    if [[ -f "$STATE/backup/pve-no-subscription.created" ]]; then
      REMOVE_NO_SUB=1
    elif [[ ! -d "$STATE/backup" ]] \
        && grep -q '^Components: pve-no-subscription$' "$NO_SUB" \
        && grep -q '^URIs: http://download.proxmox.com/debian/pve$' "$NO_SUB"; then
      # Установки до появления резервных копий: файл создавал firstboot-хук.
      REMOVE_NO_SUB=1
    fi
  fi
  if [[ "$REMOVE_NO_SUB" == "1" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then act "удалить $NO_SUB"; else rm -f "$NO_SUB"; act "удалён $NO_SUB"; fi
  fi

  CONSOLE=/etc/default/console-setup
  if ! restore_file console-setup "$CONSOLE" && [[ -f "$CONSOLE" ]] \
      && grep -q '^CODESET="CyrSlav"' "$CONSOLE" \
      && grep -q '^FONTFACE="Terminus"' "$CONSOLE" \
      && grep -Eq '^FONTSIZE="(16x32|8x16)"' "$CONSOLE"; then
    if [[ "$DRY_RUN" == "1" ]]; then
      act "вернуть стандартные настройки шрифта консоли в $CONSOLE"
    else
      sed -i -e 's/^CODESET=.*/CODESET="Lat15"/' \
             -e 's/^FONTFACE=.*/FONTFACE="Fixed"/' \
             -e 's/^FONTSIZE=.*/FONTSIZE="16"/' "$CONSOLE"
      command -v setupcon >/dev/null 2>&1 && setupcon --force >/dev/null 2>&1 || true
      act "возвращён стандартный шрифт консоли"
    fi
  fi
fi

# 3. Удаляем файлы и каталоги Wizard/установщика.
remove_path() {
  local path="$1"
  [[ -e "$path" || -L "$path" ]] || return 0
  if [[ "$DRY_RUN" == "1" ]]; then
    act "удалить $path"
  else
    rm -rf -- "$path"
    act "удалён $path"
  fi
}
remove_file() {
  local path="$1"
  [[ -e "$path" || -L "$path" ]] || return 0
  if [[ "$DRY_RUN" == "1" ]]; then
    act "удалить $path"
  else
    rm -f -- "$path"
    act "удалён $path"
  fi
}

remove_path "$WIZARD_UNIT"
remove_file "/etc/systemd/system/multi-user.target.wants/selfhost-wizard-tui.service"
remove_path "$DIR"
remove_path "$STATE"

if [[ -d "$CFG" ]]; then
  if [[ "$KEEP_SMB_CREDS" == "1" ]]; then
    if [[ "$DRY_RUN" == "1" ]]; then
      act "удалить $CFG/*, сохранив smb-share.credentials (нужен selfhost-smb-mount.service)"
    else
      find "$CFG" -mindepth 1 -maxdepth 1 ! -name 'smb-share.credentials' \
        -exec rm -rf -- {} +
      act "очищен $CFG (сохранён smb-share.credentials для SMB-сервиса)"
    fi
  else
    remove_path "$CFG"
  fi
fi

for f in /usr/local/bin/start-samohosting \
         /usr/local/bin/start-install \
         /usr/local/bin/samohosting-wizard; do
  remove_file "$f"
done

remove_file /root/selfhost-firstboot.done
remove_file /root/selfhost-firstboot.report
remove_file /var/log/selfhost-firstboot.log
remove_file /var/log/selfhost-tui.log
remove_file /var/log/samohosting_installer-update.log

for f in /tmp/selfhost-*.sh /tmp/selfhost-*.py /tmp/selfhost-answer.* /tmp/addon.sh; do
  [[ -e "$f" ]] || continue
  remove_file "$f"
done

if [[ "$DRY_RUN" != "1" ]]; then
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl reset-failed selfhost-wizard-tui.service >/dev/null 2>&1 || true
fi

echo
if [[ "$DRY_RUN" == "1" ]]; then
  echo "== Режим --dry-run: ничего не изменено =="
  echo "При реальном запуске будут сохранены:"
else
  echo "== Готово =="
  echo "Wizard и служебные файлы установщика удалены."
  echo "Сохранены без изменений:"
fi
echo "  - все контейнеры, VM и их данные;"
[[ "$KEEP_SMB_CREDS" == "1" ]] && \
  echo "  - SMB-сервис хоста selfhost-smb-mount.service, его скрипт, лог и /etc/samohosting_installer/smb-share.credentials;"
echo "  - /mnt/credentials/credentials.txt и общая папка /mnt/smb_share."
if [[ "$DRY_RUN" != "1" ]]; then
  echo
  echo "Чтобы снова установить Wizard:"
  echo "  curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash"
fi

# Команда удаляет и саму себя — на хосте не остаётся файлов установщика.
if [[ "$DRY_RUN" != "1" && -f "$SELF" ]]; then
  rm -f -- "$SELF"
fi
