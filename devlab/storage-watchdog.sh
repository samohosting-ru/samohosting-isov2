#!/usr/bin/env bash
# Сторож хранилища для ночного E2E-прогона.
# Каждые 30 секунд проверяет thin-pool хоста и вложенный local-lvm VM 900.
# При приближении к заполнению останавливает мастер и все app-sweep-процессы.
set -u
ROOT="/opt/samohosting-iso-v2"
OUT="$ROOT/devlab/out/full-sweep"
LOG="$OUT/watchdog.log"
STOPFLAG="$OUT/WATCHDOG_STOP"
KEY="$ROOT/devlab/keys/devlab_ed25519"
VM900_IP="192.168.1.180"
fail_ssh=0

stop_all() {
  {
    echo "=== $(date -u +%FT%TZ) ALARM: $* ==="
    echo "host local-lvm: $(pvesm status | awk '$1=="local-lvm"{print "used=" $7 " avail_kb=" $6}')"
  } >>"$LOG"
  echo "$(date -u +%FT%TZ) $*" >"$STOPFLAG"
  pkill -TERM -f '^python3 devlab/fleet-sweep.py' 2>/dev/null || true
  pkill -TERM -f '^/usr/bin/python3 /opt/samohosting-iso-v2/devlab/app-sweep.py' 2>/dev/null || true
  pkill -TERM -f '^ssh -i /opt/samohosting-iso-v2/devlab/keys/devlab_ed25519' 2>/dev/null || true
  echo "=== $(date -u +%FT%TZ) fleet stopped by watchdog ===" >>"$LOG"
  exit 0
}

while true; do
  read -r used_pct avail_kb < <(
    pvesm status | awk '$1=="local-lvm"{gsub("%","",$7); print $7, $6}'
  )
  if [[ -n "${used_pct:-}" && -n "${avail_kb:-}" ]]; then
    if (( used_pct >= 88 )) || (( avail_kb < 94371840 )); then
      stop_all "host local-lvm nearly full: used=${used_pct}% avail_kb=${avail_kb}"
    fi
  else
    stop_all "cannot read host local-lvm status"
  fi

  all_ok=1
  ips=("$VM900_IP")
  if [[ -f "$ROOT/devlab/out/fleet-workers.tsv" ]]; then
    while IFS=$'\t' read -r _vmid wip _mac _pool; do
      [[ -n "${wip:-}" ]] && ips+=("$wip")
    done < "$ROOT/devlab/out/fleet-workers.tsv"
  fi
  declare -A seen_ip=()
  for wip in "${ips[@]}"; do
    [[ -n "${seen_ip[$wip]:-}" ]] && continue
    seen_ip[$wip]=1
    nested="$(timeout 8 ssh -i "$KEY" -o BatchMode=yes \
      -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
      -o ConnectTimeout=4 -o LogLevel=ERROR "root@$wip" \
      "pvesm status | awk '\$1==\"local-lvm\"{gsub(\"%\",\"\",\$7); print \$7, \$6}'" 2>/dev/null || true)"
    if [[ -n "$nested" ]]; then
      read -r n_pct n_avail <<<"$nested"
      if [[ -n "${n_pct:-}" && -n "${n_avail:-}" ]] && (( n_pct >= 92 || n_avail < 3145728 )); then
        stop_all "worker $wip nested local-lvm nearly full: used=${n_pct}% avail_kb=${n_avail}"
      fi
    else
      all_ok=0
    fi
  done
  if (( all_ok )); then fail_ssh=0; else fail_ssh=$((fail_ssh + 1)); fi
  if (( fail_ssh >= 5 )); then
    stop_all "worker SSH unreachable 5 checks in a row"
  fi
  mem_avail_kb="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null || true)"
  if [[ -n "${mem_avail_kb:-}" ]] && (( mem_avail_kb < 2621440 )); then
    stop_all "host MemAvailable below 2.5 GiB: ${mem_avail_kb} kB"
  fi
  sleep 30
done
