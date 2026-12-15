#!/bin/bash
# Запуск консольного wizard Proxmox Selfhosting Edition на tty1.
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
systemctl start selfhost-wizard-tui.service
echo "Wizard запущен на tty1 (Proxmox Selfhosting Edition)"
