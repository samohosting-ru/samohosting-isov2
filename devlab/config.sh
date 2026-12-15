#!/usr/bin/env bash
# shellcheck disable=SC2034  # переменные используются скриптами, которые source'ят этот файл
# Параметры лаборатории. Значения, которые принадлежат продукту (FQDN, IP, MAC,
# ФС, диск), берутся из build.toml — здесь только то, что относится к этой VM.
set -euo pipefail

DEVLAB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$DEVLAB_DIR")"
BUILD_TOML="${ROOT_DIR}/build.toml"

cfg() {
  python3 - "$BUILD_TOML" "$1" <<'PY'
import sys, tomllib
cur = tomllib.load(open(sys.argv[1], "rb"))
for part in sys.argv[2].split("."):
    cur = cur[part]
print(cur[0] if isinstance(cur, list) and cur else ("" if isinstance(cur, list) else cur))
PY
}

VMID="${VMID:-900}"
VM_NAME="$(cfg identity.hostname)"
VM_MEM="${VM_MEM:-16384}"   # 16 GB — нижний порог тренировки (профиль "Comfortable")
VM_CORES="${VM_CORES:-12}"
VM_DISK_GB="${VM_DISK_GB:-40}"
VM_STORAGE="${VM_STORAGE:-local-lvm}"
BRIDGE="${BRIDGE:-vmbr0}"

LAB_MAC="$(cfg network.mac)"
LAB_CIDR="$(cfg network.cidr)"
LAB_IP="${LAB_CIDR%/*}"
LAB_GW="$(cfg network.gateway)"
LAB_FQDN="$(cfg identity.hostname).$(cfg identity.domain)"

ISO_DIR="/var/lib/vz/template/iso"
SRC_ISO="proxmox-ve_9.2-1.iso"
SRC_ISO_URL="https://enterprise.proxmox.com/iso/proxmox-ve_9.2-1.iso"
SRC_ISO_SHA256="4e88fe416df9b527624a175f24c9aa07c714d3332afb1ee3dbf3879573ef2c6c"
BUILD_ISO="selfhost-v2-dev.iso"
BUILD_ISO_PATH="${ISO_DIR}/${BUILD_ISO}"

OUT_DIR="${DEVLAB_DIR}/out"
KEYS_DIR="${DEVLAB_DIR}/keys"
SSH_KEY="${KEYS_DIR}/devlab_ed25519"
ANSWER_FILE="${OUT_DIR}/answer.toml"
FIRSTBOOT_HOOK="${DEVLAB_DIR}/firstboot/install-firstboot.sh"
EVIDENCE_FILE="${OUT_DIR}/evidence.json"
INSTALL_TIMEOUT="${INSTALL_TIMEOUT:-1200}"   # 20 мин на установку
SSH_TIMEOUT="${SSH_TIMEOUT:-300}"            # 5 мин на подъём SSH после старта
