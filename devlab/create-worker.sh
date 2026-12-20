#!/usr/bin/env bash
# Создать временную VM-воркер для пакетного E2E-прогона приложений.
#
#   bash devlab/create-worker.sh <vmid> <mac> <ip-pool> [mem_mb] [cores] [disk_gb]
# Пример:
#   bash devlab/create-worker.sh 910 BC:24:11:51:09:10 231-236 6144 4 120
#
# Ставит PVE с нашего ISO (как devlab/run.sh), после загрузки останавливает
# TUI, чистит состояние, заливает актуальные dist/install-engine.py и
# dist/catalog.json, настраивает прокси и отдельный диапазон статических IP.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

WID="${1:?vmid}"
MAC="${2:?mac}"
POOL="${3:?ip-pool, например 231-236}"
WMEM="${4:-6144}"
WCORES="${5:-4}"
WDISK="${6:-120}"

[[ -f "$BUILD_ISO_PATH" ]] || { echo "нет $BUILD_ISO_PATH — сначала build-iso.sh" >&2; exit 1; }
if qm status "$WID" >/dev/null 2>&1; then
  echo "VMID $WID уже занят" >&2
  exit 1
fi

SSH_OPTS=(-o BatchMode=yes -o StrictHostKeyChecking=no
          -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o LogLevel=ERROR)
ssh_to() {
  local ip="$1"; shift
  ssh -i "$SSH_KEY" "${SSH_OPTS[@]}" "root@$ip" "$@"
}

echo "[worker $WID] создаю VM: mem=${WMEM}MB cores=${WCORES} disk=${WDISK}G pool=$POOL"
qm create "$WID" \
  --name "worker-$WID" \
  --ostype l26 \
  --memory "$WMEM" \
  --cores "$WCORES" \
  --cpu host \
  --bios ovmf \
  --efidisk0 "local-lvm:1,efitype=4m,pre-enrolled-keys=0" \
  --scsihw virtio-scsi-single \
  --scsi0 "local-lvm:${WDISK},discard=on" \
  --ide2 "local:iso/${BUILD_ISO},media=cdrom" \
  --boot order=ide2 \
  --net0 "virtio,bridge=${BRIDGE},macaddr=${MAC}" \
  --serial0 socket \
  --vga std \
  --agent enabled=1 \
  --onboot 0
qm start "$WID"

echo "[worker $WID] жду установку PVE из ISO (экран выбора диска — Enter)"
start_ts="$(date +%s)"
deadline=$((start_ts + INSTALL_TIMEOUT))
saw_running=0
confirms=0
while (( $(date +%s) < deadline )); do
  st="$(qm status "$WID" 2>/dev/null | awk '{print $2}' || echo missing)"
  [[ "$st" == "running" ]] && saw_running=1
  if [[ "$st" == "running" ]] && (( confirms < 4 )); then
    if python3 "$DEVLAB_DIR/detect-picker.py" "$WID" 2>/dev/null; then
      echo "[worker $WID] экран подтверждения диска — Enter"
      qm sendkey "$WID" ret >/dev/null 2>&1 || true
      confirms=$((confirms + 1))
      sleep 2
    fi
  fi
  if (( saw_running )) && [[ "$st" == "stopped" ]]; then
    break
  fi
  sleep 2
done
st="$(qm status "$WID" 2>/dev/null | awk '{print $2}' || echo missing)"
if [[ "$st" != "stopped" ]]; then
  echo "[worker $WID] установка не завершилась power-off (status=$st)" >&2
  exit 1
fi
echo "[worker $WID] установка PVE завершена за $(( $(date +%s) - start_ts ))s, грузим с диска"
qm set "$WID" --boot order=scsi0 >/dev/null
qm start "$WID"

ip=""
deadline=$(( $(date +%s) + SSH_TIMEOUT ))
while (( $(date +%s) < deadline )); do
  ip="$(python3 "$DEVLAB_DIR/find-lab-ip.py" --mac "$MAC" --bridge "$BRIDGE" 2>/dev/null || true)"
  if [[ -n "$ip" ]] && ssh_to "$ip" true 2>/dev/null; then
    break
  fi
  ip=""
  sleep 3
done
if [[ -z "$ip" ]]; then
  echo "[worker $WID] SSH не поднялся" >&2
  exit 1
fi
echo "[worker $WID] SSH доступен: $ip"

# Даём firstboot-хуку завершиться, затем гасим TUI, чтобы он не начал установку базы.
for _ in $(seq 1 60); do
  if ssh_to "$ip" 'test -f /root/selfhost-firstboot.done' 2>/dev/null; then
    break
  fi
  sleep 3
done
ssh_to "$ip" 'bash -s' <<'REMOTE'
set -u
systemctl stop selfhost-wizard-tui.service 2>/dev/null || true
systemctl disable selfhost-wizard-tui.service 2>/dev/null || true
pkill -f '/opt/samohosting_installer/wizard-tui.py' 2>/dev/null || true
pkill -f '/opt/samohosting_installer/run-wizard.sh' 2>/dev/null || true
pkill -f '/opt/samohosting_installer/install.py' 2>/dev/null || true
for id in $(pct list 2>/dev/null | awk 'NR>1{print $1}'); do
  pct stop "$id" >/dev/null 2>&1 || true
  pct destroy "$id" --force 1 --destroy-unreferenced-disks 1 >/dev/null 2>&1 || true
done
rm -f /var/lib/samohosting_installer/containers.json \
      /var/lib/samohosting_installer/install-state.json
rm -rf /var/lib/samohosting_installer/logs
mkdir -p /var/lib/samohosting_installer
exit 0
REMOTE

echo "[worker $WID] заливаю актуальный движок/каталог и настройки"
ssh_to "$ip" 'cat > /opt/samohosting_installer/install.py' < "$ROOT_DIR/dist/install-engine.py"
ssh_to "$ip" 'cat > /opt/samohosting_installer/install-local.py' < "$ROOT_DIR/dist/install-engine.py"
ssh_to "$ip" 'cat > /var/lib/samohosting_installer/catalog.json' < "$ROOT_DIR/dist/catalog.json"

printf '%s\n' "$POOL" | ssh_to "$ip" 'cat > /etc/samohosting_installer/ip.pool'
printf '%s\n' "200" | ssh_to "$ip" 'cat > /etc/samohosting_installer/ip.base'

PROXY_URL="${PROXY_URL:-}"
if [[ -z "$PROXY_URL" ]]; then
  PROXY_URL="$(ssh -i "$SSH_KEY" "${SSH_OPTS[@]}" "root@${LAB_IP}" \
    'cat /etc/samohosting_installer/proxy.url 2>/dev/null' 2>/dev/null || true)"
fi
if [[ -n "$PROXY_URL" ]]; then
  printf '%s\n' "$PROXY_URL" | ssh_to "$ip" \
    'cat > /etc/samohosting_installer/proxy.url && chmod 600 /etc/samohosting_installer/proxy.url'
fi

ssh_to "$ip" 'chmod 755 /opt/samohosting_installer/install.py /opt/samohosting_installer/install-local.py
chmod 644 /var/lib/samohosting_installer/catalog.json
python3 -m py_compile /opt/samohosting_installer/install.py
printf "ct=%s tui=%s proxy=%s pool=%s\n" \
  "$(pct list 2>/dev/null | tail -n +2 | wc -l)" \
  "$(systemctl is-active selfhost-wizard-tui.service 2>/dev/null || true)" \
  "$(cat /etc/samohosting_installer/proxy.url 2>/dev/null || echo нет)" \
  "$(cat /etc/samohosting_installer/ip.pool)"'

mkdir -p "$OUT_DIR"
(
  flock 9
  if [[ -f "$OUT_DIR/fleet-workers.tsv" ]]; then
    grep -v "^${WID}"$'\t' "$OUT_DIR/fleet-workers.tsv" > "$OUT_DIR/fleet-workers.tsv.tmp" || true
    mv "$OUT_DIR/fleet-workers.tsv.tmp" "$OUT_DIR/fleet-workers.tsv"
  fi
  printf '%s\t%s\t%s\t%s\n' "$WID" "$ip" "$MAC" "$POOL" >> "$OUT_DIR/fleet-workers.tsv"
) 9> "$OUT_DIR/fleet-workers.tsv.lock"
printf '%s\t%s\t%s\t%s\n' "$WID" "$ip" "$MAC" "$POOL"
echo "[worker $WID] готов: $ip (pool $POOL)"
