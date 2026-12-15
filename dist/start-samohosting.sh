#!/bin/bash
# Запуск консольного wizard Proxmox Selfhosting Edition (команда start-samohosting).
# В интерактивном терминале (SSH / Web GUI Shell) запускает TUI прямо в нём;
# без терминала — через systemd-сервис на tty1.
set -euo pipefail
if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Запустите от root" >&2
  exit 1
fi
if [[ ! -x /opt/samohosting_installer/run-wizard.sh ]] || \
   [[ ! -f /etc/systemd/system/selfhost-wizard-tui.service ]]; then
  echo "Wizard не установлен. На обычном PVE выполните bootstrap:" >&2
  echo "  curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash" >&2
  exit 1
fi
if [[ -t 0 && -t 1 ]]; then
  exec /bin/bash /opt/samohosting_installer/run-wizard.sh
fi
systemctl start selfhost-wizard-tui.service
echo "Wizard запущен на tty1 (Proxmox Selfhosting Edition)"
