#!/usr/bin/env bash
# Создать лабораторную VM и начать установку с нашего ISO.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

if qm status "$VMID" >/dev/null 2>&1; then
  echo "VMID $VMID уже занят — сначала devlab/destroy.sh" >&2
  exit 1
fi
[[ -f "$BUILD_ISO_PATH" ]] || { echo "нет $BUILD_ISO_PATH — сначала build-iso.sh" >&2; exit 1; }

qm create "$VMID" \
  --name "$VM_NAME" \
  --ostype l26 \
  --memory "$VM_MEM" \
  --cores "$VM_CORES" \
  --cpu host \
  --bios ovmf \
  --efidisk0 "${VM_STORAGE}:1,efitype=4m,pre-enrolled-keys=0" \
  --scsihw virtio-scsi-single \
  --scsi0 "${VM_STORAGE}:${VM_DISK_GB}" \
  --ide2 "local:iso/${BUILD_ISO},media=cdrom" \
  --boot order=ide2 \
  --net0 "virtio,bridge=${BRIDGE},macaddr=${LAB_MAC}" \
  --serial0 socket \
  --vga std \
  --agent enabled=1 \
  --onboot 0

qm start "$VMID"
echo "VM $VMID запущена, идёт автоматическая установка (таймаут ${INSTALL_TIMEOUT}s)"
