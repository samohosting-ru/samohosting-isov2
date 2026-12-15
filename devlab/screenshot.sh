#!/usr/bin/env bash
# Снимок экрана VM через QEMU monitor (для доказательства «что видно на консоли»).
# Не отправляет quit: VM продолжает работать.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

NAME="${1:-screen}"
mkdir -p "$OUT_DIR"

if ! qm status "$VMID" 2>/dev/null | grep -q running; then
  echo "VM $VMID не запущена — снимок невозможен" >&2
  exit 1
fi

PPM="$OUT_DIR/${NAME}-$(date +%Y%m%d-%H%M%S).ppm"
python3 - "$VMID" "$PPM" <<'PY'
import json, socket, sys, time
vmid, path = sys.argv[1], sys.argv[2]
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(f"/var/run/qemu-server/{vmid}.qmp")
s.settimeout(5)
f = s.makefile("rwb", buffering=0)

def read_msg():
    while True:
        line = f.readline()
        if not line:
            raise RuntimeError("QMP закрыл соединение")
        msg = json.loads(line)
        if "event" in msg:
            continue
        return msg

read_msg()  # приветствие QMP
f.write(json.dumps({"execute": "qmp_capabilities"}).encode() + b"\n")
read_msg()
f.write(json.dumps({"execute": "screendump", "arguments": {"filename": path}}).encode() + b"\n")
resp = read_msg()
if "error" in resp:
    raise SystemExit(f"QMP screendump: {resp['error']}")
time.sleep(0.5)
s.close()
PY

[[ -s "$PPM" ]] || { echo "пустой screendump" >&2; exit 1; }
if command -v pnmtopng >/dev/null 2>&1; then
  pnmtopng "$PPM" >"${PPM%.ppm}.png" && rm -f "$PPM" && echo "${PPM%.ppm}.png"
else
  echo "$PPM"
fi
