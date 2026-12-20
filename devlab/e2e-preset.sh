#!/usr/bin/env bash
# E2E-проверка базового пресета (samohosting-home) после чистой установки ISO.
# Ожидает автоматическую установку из TUI/движка и проверяет состав, контейнеры,
# ссылки, SMB-монт, credentials и локальную папку nextExplorer.
#
# Запуск после чистого devlab/run.sh --force:
#   bash devlab/e2e-preset.sh
# Результаты: devlab/out/preset-e2e.json, лог devlab/out/preset-e2e.log.
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"
ensure_lab_ip || { echo "не нашёл лабораторную VM ($LAB_FQDN, MAC $LAB_MAC)" >&2; exit 1; }
mkdir -p "$OUT_DIR"
LOG="$OUT_DIR/preset-e2e.log"
OUT="$OUT_DIR/preset-e2e.json"
: >"$LOG"
exec > >(tee -a "$LOG") 2>&1

SSH=(ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no \
     -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=8 "root@$LAB_IP")
EXPECTED="$(python3 - "$ROOT_DIR/catalog/presets.toml" <<'PY'
import sys, tomllib
d = tomllib.load(open(sys.argv[1], "rb"))
for p in d.get("preset", []):
    if p.get("id") == "samohosting-home":
        print(",".join(p.get("apps") or []))
        break
PY
)"
if [[ -z "$EXPECTED" ]]; then
  echo "не найден пресет samohosting-home в catalog/presets.toml" >&2
  exit 1
fi
echo "ожидаемый состав пресета: $EXPECTED"

TIMEOUT="${SELFHOST_PRESET_TIMEOUT:-1800}"
start=$(date +%s)
DONE=0
while (( $(date +%s) - start < TIMEOUT )); do
  st="$("${SSH[@]}" 'python3 - <<"PY" 2>/dev/null
import json, os
p = "/var/lib/samohosting_installer/install-state.json"
if not os.path.exists(p):
    print("NONE")
else:
    try:
        d = json.load(open(p))
        s = d.get("summary") or {}
        print(("RUN" if d.get("running") else "DONE"),
              s.get("ok", 0), s.get("failed", 0), s.get("skipped", 0),
              d.get("progress"), d.get("name"))
    except Exception as exc:
        print("ERR", exc)
PY' 2>/dev/null || echo SSHERR)"
  echo "$(date +%T) state: $st"
  case "$st" in
    DONE\ *)
      set -- $st
      # DONE ok failed skipped ...
      if [[ "${3:-1}" = "0" && $(( ${2:-0} + ${4:-0} )) -gt 0 ]]; then
        DONE=1; break
      fi
      if [[ "${3:-0}" -gt 0 ]]; then
        echo "пресет завершился с ошибками: ok=${2:-?} failed=${3:-?} (не ждём таймаут)" >&2
        exit 1
      fi ;;
  esac
  sleep 10
done
if [[ "$DONE" != "1" ]]; then
  echo "пресет не завершился успешно за ${TIMEOUT}s" >&2
  exit 1
fi

RESULT="$("${SSH[@]}" "EXPECTED_APPS='$EXPECTED' python3 -" <<'PY'
import json, os, re, subprocess
apps = [x for x in os.environ["EXPECTED_APPS"].split(",") if x]
def sh(cmd, t=20):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t)
    except Exception as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))
def ssh_json(path):
    try:
        return json.load(open(path))
    except Exception:
        return {}
state = ssh_json("/var/lib/samohosting_installer/install-state.json")
containers = ssh_json("/var/lib/samohosting_installer/containers.json")
checks = []
def add(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})
summary = state.get("summary") or {}
add("install_summary_failed_0", summary.get("failed", 1) == 0, summary)
add("install_not_running", not state.get("running"), state.get("name"))
by_app = {a.get("id"): a for a in state.get("apps", [])}
for app in apps:
    meta = containers.get(app) or {}
    add(f"container_record:{app}", bool(meta.get("ctid") or meta.get("vmid")), meta)
    ctid = meta.get("ctid")
    if ctid:
        r = sh(["pct", "status", str(ctid)])
        actual = (r.stdout or r.stderr).strip()
    elif meta.get("vmid"):
        r = sh(["qm", "status", str(meta["vmid"])])
        actual = (r.stdout or r.stderr).strip()
    else:
        actual = "нет записи"
    add(f"running:{app}", "running" in actual, actual)
    st = by_app.get(app) or {}
    add(f"status:{app}", st.get("status") in ("ok", "skipped"), st.get("status"))
    url = meta.get("url")
    if url:
        r = sh(["curl", "-k", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                "--max-time", "8", url], t=12)
        code = (r.stdout or "").strip()
        add(f"http:{app}", code not in ("", "000"), f"{url} -> {code}")
# SMB CIFS mount on host
r = sh(["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", "/mnt/smb_share"])
add("host_smb_cifs", (r.stdout or "").strip() == "cifs", (r.stdout or r.stderr).strip())
# credentials footers
try:
    cred = open("/mnt/credentials/credentials.txt", encoding="utf-8").read()
except Exception:
    cred = ""
add("credentials_title", "Proxmox Samohosting Edition v 2.0" in cred)
add("credentials_smb_note", "selfhost-smb-mount.service" in cred and "nano /mnt/credentials/credentials.txt" in cred)
add("credentials_smb_line", "SMB Share:" in cred)
add("credentials_ip_note",
    "РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ" in cred
    and "Рекомендуем закрепить на вашем сетевом оборудовании следующие адреса и порты:" in cred
    and cred.find("РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ")
        < cred.find("ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ"))
for app in apps:
    meta = containers.get(app) or {}
    app_ip = (meta.get("ip") or "").strip()
    if not app_ip:
        continue
    if app == "samba":
        port = "445"
    else:
        port_match = re.match(r"^https?://[^/:]+:(\d+)",
                              str(meta.get("url") or ""))
        port = port_match.group(1) if port_match else ""
    expected = f"— {app_ip}:{port}" if port else f"— {app_ip}"
    add(f"credentials_ip:{app}",
        any(ln.strip().endswith(expected) for ln in cred.splitlines()),
        expected[2:])
# nextExplorer local folder in its CT
ne = (containers.get("nextexplorer") or {}).get("ctid")
if ne:
    r = sh(["pct", "exec", str(ne), "--", "test", "-d", "/mnt/nextExplorer_CT_local_folder"])
    add("nextExplorer_local_folder", r.returncode == 0,
        "/mnt/nextExplorer_CT_local_folder")
else:
    add("nextExplorer_local_folder", False, "нет nextexplorer")
# OnlyOffice + автоматическая связка с nextExplorer (базовый пресет).
oo_info = containers.get("onlyoffice") or {}
oo = oo_info.get("ctid")
if oo and ne:
    oo_url = oo_info.get("url") or f"http://{oo_info.get('ip')}:8083"
    add("onlyoffice_url_port", oo_url.endswith(":8083"), oo_url)
    r = sh(["pct", "exec", str(oo), "--", "curl", "-sS", "--max-time", "8",
            "http://127.0.0.1:8083/healthcheck"])
    add("onlyoffice_healthcheck", (r.stdout or "").strip() == "true",
        (r.stdout or r.stderr).strip())
    r = sh(["pct", "exec", str(oo), "--", "python3", "-c",
            "import json; d=json.load(open('/etc/onlyoffice/documentserver/local.json')); "
            "print(d['services']['CoAuthoring']['secret']['session']['string'])"])
    oo_secret = (r.stdout or "").strip()
    r = sh(["pct", "exec", str(ne), "--", "cat", "/etc/nextExplorer/.env"])
    ne_env = r.stdout or ""
    add("next_explorer_onlyoffice_url",
        bool(oo_url) and f"ONLYOFFICE_URL={oo_url}" in ne_env, oo_url)
    add("next_explorer_onlyoffice_secret",
        bool(oo_secret) and f"ONLYOFFICE_SECRET={oo_secret}" in ne_env)
    ne_url = (containers.get("nextexplorer") or {}).get("url") or ""
    add("next_explorer_public_url",
        bool(ne_url) and f"PUBLIC_URL={ne_url}" in ne_env, ne_url)
    add("credentials_onlyoffice",
        "ONLYOFFICE: URL" in cred and bool(oo_secret) and oo_secret in cred)
    add("credentials_onlyoffice_disable",
        "Как отключить интеграцию ONLYOFFICE" in cred
        and "systemctl restart nextexplorer" in cred)
    r = sh(["pct", "exec", str(ne), "--", "curl", "-sS", "--max-time", "8",
            "http://127.0.0.1:3000/api/features"])
    try:
        feats = json.loads(r.stdout or "{}")
    except Exception:
        feats = {}
    add("next_explorer_onlyoffice_enabled",
        bool((feats.get("onlyoffice") or {}).get("enabled")),
        (feats.get("onlyoffice") or {}))
# dashboard config includes installed apps section or known apps
try:
    dash = open("/var/lib/samohosting_installer/dashy-conf.yml", encoding="utf-8").read()
except Exception:
    dash = ""
add("dashy_config_present", bool(dash.strip()) and "sections:" in dash)
add("dashy_smb_link", "smb://" in dash and "smb_share" in dash)
passed = all(c["ok"] for c in checks)
print(json.dumps({"generated_at": __import__("datetime").datetime.now().astimezone().isoformat(timespec="seconds"),
                  "expected_apps": apps, "passed": passed, "checks": checks},
                 ensure_ascii=False, indent=2))
PY
)"
printf '%s\n' "$RESULT" > "$OUT"
echo "$RESULT" | tail -80
python3 - "$OUT" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
failed = [c for c in d.get("checks", []) if not c.get("ok")]
print(f"ИТОГ PRESET E2E: {'OK' if d.get('passed') else 'FAIL'} "
      f"({len(d.get('checks', [])) - len(failed)}/{len(d.get('checks', []))})")
for c in failed:
    print("  FAIL", c["name"], c.get("detail", ""))
sys.exit(0 if d.get("passed") else 1)
PY
