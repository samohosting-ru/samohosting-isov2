#!/usr/bin/env bash
# Проверить, что установка реально удалась. Пишет devlab/out/evidence.json.
# Код возврата 1, если хоть одна проверка не ok.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

CHECKFILE="$OUT_DIR/checks.tsv"
: >"$CHECKFILE"
add() { printf '%s\t%s\t%s\n' "$1" "$2" "${3//$'\t'/ }" >>"$CHECKFILE"; }

ssh_lab() {
  ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no \
      -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 \
      "root@$LAB_IP" "$@"
}

echo "== ищем VM по MAC $LAB_MAC и ждём SSH (до ${SSH_TIMEOUT}s) =="
reachable=0
for ((i = 0; i < SSH_TIMEOUT; i += 5)); do
  find_lab_ip >/dev/null 2>&1 || true
  if [[ -n "${LAB_IP:-}" ]]; then
    if out="$(ssh_lab 'hostname -f' 2>/dev/null)"; then
      if [[ "$out" == "$LAB_FQDN" ]]; then
        reachable=1
        break
      fi
      echo "  отвечает чужой хост: $out"
    fi
  fi
  sleep 5
done

if (( reachable )); then
  add ssh ok "ssh root@${LAB_IP:-?}, hostname совпал (DHCP)"
else
  add ssh fail "SSH не поднялся за ${SSH_TIMEOUT}s"
fi

# Хук first-boot идёт после SSH (ordering = fully-up), поэтому ждём его отдельно,
# иначе проверки гоняются раньше, чем сервис успел стартовать.
if (( reachable )); then
  echo "== ждём firstboot-хук (маркер, до 180s) =="
  for ((i = 0; i < 180; i += 5)); do
    if ssh_lab 'test -s /root/selfhost-firstboot.done' 2>/dev/null; then
      break
    fi
    sleep 5
  done
fi

if (( reachable )); then
  add fqdn ok "$(ssh_lab 'hostname -f')"

  pve=""
  for _ in 1 2 3 4 5 6; do
    pve="$(ssh_lab 'pveversion' 2>/dev/null || true)"
    [[ -n "$pve" ]] && break
    sleep 5
  done
  [[ "$pve" == pve-manager/9.2* ]] && add pve_version ok "$pve" || add pve_version fail "${pve:-пусто}"

  if ssh_lab 'test -s /root/selfhost-firstboot.done'; then
    add firstboot_marker ok "$(ssh_lab 'cat /root/selfhost-firstboot.done')"
  else
    add firstboot_marker fail "маркера /root/selfhost-firstboot.done нет"
  fi

  if ssh_lab 'test -s /root/selfhost-firstboot.report'; then
    add firstboot_report ok "$(ssh_lab 'head -c 200 /root/selfhost-firstboot.report | tr "\n" "; "')"
  else
    add firstboot_report fail "отчёта хука нет"
  fi

  nostub="$(ssh_lab 'systemctl is-active selfhost-stub.service 2>/dev/null || true')"
  [[ "$nostub" != active ]] && add no_stub ok "веб-заглушка отсутствует" || add no_stub fail "selfhost-stub всё ещё активен"

  tui="$(ssh_lab 'systemctl is-active selfhost-wizard-tui.service' 2>/dev/null || true)"
  [[ "$tui" == active ]] && add wizard_tui ok "$tui" || add wizard_tui fail "$tui"

  getty_en="$(ssh_lab 'systemctl is-enabled getty@tty1.service 2>&1' || true)"
  getty_ac="$(ssh_lab 'systemctl is-active getty@tty1.service 2>&1' || true)"
  if [[ "$getty_en" == enabled && "$getty_ac" != active ]]; then
    add getty_tty1 ok "enabled, сейчас $getty_ac (tty1 занят wizard); после reboot будет PVE login"
  else
    add getty_tty1 fail "enabled=$getty_en active=$getty_ac"
  fi

  stor="$(ssh_lab "pvesm status --storage $VM_STORAGE 2>/dev/null | awk 'NR==2 {print \$2, \$3}'" || true)"
  [[ "$stor" == *active* ]] && add pve_storage ok "$stor" || add pve_storage fail "$stor"

  rootfs="$(ssh_lab "df -h / | awk 'NR==2 {print \$2, \$4, \$5}'" || true)"
  [[ -n "$rootfs" ]] && add root_fs ok "$rootfs" || add root_fs fail "df не ответил"
fi

boot="$(qm config "$VMID" | awk -F': ' '/^boot:/ {print $2}')"
[[ "$boot" == "order=scsi0" ]] && add boot_order ok "$boot" || add boot_order fail "$boot"

mac="$(qm config "$VMID" | awk -F'virtio=' '/^net0:/ {print $2}' | cut -d, -f1)"
[[ "${mac^^}" == "${LAB_MAC^^}" ]] && add vm_mac ok "$mac" || add vm_mac fail "$mac"

SHOT="$(bash "$DEVLAB_DIR/screenshot.sh" after-boot 2>/dev/null || true)"

python3 - "$EVIDENCE_FILE" "$CHECKFILE" "$VMID" "$LAB_IP" "$LAB_FQDN" "$SHOT" <<'PY'
import datetime, json, os, sys
path, checks_path, vmid, ip, fqdn, shot = sys.argv[1:7]
checks = []
for line in open(checks_path):
    name, status, detail = line.rstrip("\n").split("\t", 2)
    checks.append({"name": name, "status": status, "detail": detail})
doc = {
    "generated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "vmid": int(vmid),
    "ip": ip,
    "fqdn": fqdn,
    "passed": all(c["status"] == "ok" for c in checks),
    "checks": checks,
    "artifacts": {"screenshot": shot or None},
}
json.dump(doc, open(path, "w"), ensure_ascii=False, indent=2)
print(f"evidence: {path}")
PY

echo "== проверки =="
awk -F'\t' '{printf "  [%s] %s — %s\n", ($2=="ok"?"OK":"FAIL"), $1, $3}' "$CHECKFILE"
if awk -F'\t' '$2!="ok" {exit 1}' "$CHECKFILE"; then
  echo "== всё зелёное =="
else
  echo "== есть провалы, VM $VMID оставлена для разбора =="
  exit 1
fi
