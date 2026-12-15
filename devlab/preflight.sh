#!/usr/bin/env bash
# Проверка площадки перед прогоном: всё, что должно быть готово на хосте.
# Ничего не меняет, только читает. Код возврата 1, если есть FAIL.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

PASS=0; FAIL=0
ok()   { printf '  [ OK ] %s\n' "$*"; PASS=$((PASS+1)); }
bad()  { printf '  [FAIL] %s\n' "$*"; FAIL=$((FAIL+1)); }
info() { printf '  [info] %s\n' "$*"; }

echo "== preflight =="
[[ $EUID -eq 0 ]] && ok "root" || bad "нужен root"

if [[ -e /dev/kvm ]]; then ok "/dev/kvm есть"; else bad "/dev/kvm отсутствует — вложенная виртуализация недоступна"; fi
NESTED="$(cat /sys/module/kvm_intel/parameters/nested 2>/dev/null || cat /sys/module/kvm_amd/parameters/nested 2>/dev/null || echo 0)"
[[ "$NESTED" == "1" || "$NESTED" == "Y" ]] && ok "nested virtualization = $NESTED" || bad "nested virtualization выключен ($NESTED)"

for cmd in qm pvesm proxmox-auto-install-assistant xorriso ssh curl python3; do
  command -v "$cmd" >/dev/null 2>&1 && ok "команда $cmd" || bad "нет команды $cmd"
done

ISO_AVAIL_KB="$(pvesm status --storage local | awk 'NR==2 {print $6}')"
[[ "${ISO_AVAIL_KB:-0}" -gt 4*1024*1024 ]] && ok "local: $((ISO_AVAIL_KB/1024/1024)) GB свободно" || bad "local: мало места ($((ISO_AVAIL_KB/1024)) MB)"

VM_AVAIL_KB="$(pvesm status --storage "$VM_STORAGE" | awk 'NR==2 {print $6}')"
NEED_KB=$(( (VM_DISK_GB + 20) * 1024 * 1024 ))
[[ "${VM_AVAIL_KB:-0}" -gt "$NEED_KB" ]] && ok "$VM_STORAGE: $((VM_AVAIL_KB/1024/1024)) GB свободно" || bad "$VM_STORAGE: нужно ≥ $((NEED_KB/1024/1024)) GB, есть $((VM_AVAIL_KB/1024/1024)) GB"

if qm status "$VMID" >/dev/null 2>&1; then
  bad "VMID $VMID уже занят ($VM_NAME) — запусти devlab/destroy.sh"
else
  ok "VMID $VMID свободен"
fi

if ping -c1 -W1 "$LAB_IP" >/dev/null 2>&1; then
  bad "$LAB_IP уже отвечает — выбери другой адрес в build.toml"
else
  ok "$LAB_IP свободен"
fi

# MAC в ARP может висеть STALE после удаления VM — это не конфликт.
# Проверяем, что MAC не занят другой VM на этом хосте.
conflict=""
for id in $(qm list | awk 'NR>1 {print $1}'); do
  if qm config "$id" 2>/dev/null | grep -qi "virtio=$LAB_MAC"; then
    conflict="$id"
    break
  fi
done
if [[ -n "$conflict" ]]; then
  bad "MAC $LAB_MAC занят VM $conflict"
else
  ok "MAC $LAB_MAC не занят другими VM"
fi

info "FQDN: $LAB_FQDN, диск: $VM_DISK_GB GB на $VM_STORAGE, бридж: $BRIDGE"
echo "== итог: $PASS ok, $FAIL fail =="
[[ $FAIL -eq 0 ]]
