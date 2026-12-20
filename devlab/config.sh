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
VM_DISK_GB="${VM_DISK_GB:-120}"   # полный E2E с 9 приложениями требует заметного local-lvm
VM_STORAGE="${VM_STORAGE:-local-lvm}"
BRIDGE="${BRIDGE:-vmbr0}"

# MAC лабораторной VM (только для devlab, в ISO/answer не попадает).
# Нужен, чтобы находить DHCP-адрес VM в ARP после установки.
LAB_MAC="${LAB_MAC:-BC:24:11:5E:1F:90}"
LAB_FQDN="$(cfg identity.hostname).$(cfg identity.domain)"

ISO_DIR="/var/lib/vz/template/iso"
SRC_ISO="proxmox-ve_9.2-1.iso"
SRC_ISO_URL="https://enterprise.proxmox.com/iso/proxmox-ve_9.2-1.iso"
SRC_ISO_SHA256="4e88fe416df9b527624a175f24c9aa07c714d3332afb1ee3dbf3879573ef2c6c"
BUILD_ISO="selfhost-v2-dev.iso"
BUILD_ISO_PATH="${ISO_DIR}/${BUILD_ISO}"

OUT_DIR="${DEVLAB_DIR}/out"
LAB_IP_FILE="${OUT_DIR}/lab-ip"
LAB_IP="${LAB_IP:-$(cat "$LAB_IP_FILE" 2>/dev/null || true)}"
KEYS_DIR="${DEVLAB_DIR}/keys"
SSH_KEY="${KEYS_DIR}/devlab_ed25519"
ANSWER_FILE="${OUT_DIR}/answer.toml"
FIRSTBOOT_HOOK="${DEVLAB_DIR}/firstboot/install-firstboot.sh"
EVIDENCE_FILE="${OUT_DIR}/evidence.json"
INSTALL_TIMEOUT="${INSTALL_TIMEOUT:-1200}"   # 20 мин на установку
SSH_TIMEOUT="${SSH_TIMEOUT:-300}"            # 5 мин на подъём SSH после старта

# Найти IP лабораторной VM по MAC в ARP (после DHCP-установки) и закэшировать.
find_lab_ip() {
  local ip
  ip="$(python3 "$DEVLAB_DIR/find-lab-ip.py" --mac "$LAB_MAC" --bridge "$BRIDGE" 2>/dev/null || true)"
  if [[ -n "$ip" ]]; then
    LAB_IP="$ip"
    mkdir -p "$OUT_DIR"
    printf '%s\n' "$ip" >"$LAB_IP_FILE"
    return 0
  fi
  return 1
}

# Убедиться, что SSH до LAB_IP доступен; при смене DHCP-адреса — найти заново.
ensure_lab_ip() {
  if [[ -n "${LAB_IP:-}" ]] && ssh -i "$SSH_KEY" -o BatchMode=yes \
       -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
       -o ConnectTimeout=3 "root@$LAB_IP" true 2>/dev/null; then
    return 0
  fi
  find_lab_ip || return 1
  ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no \
      -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 \
      "root@$LAB_IP" true 2>/dev/null
}
