#!/usr/bin/env python3
"""Минимальный движок установки набора через Community Helper Scripts.

Особенности:
  * приложения ставятся последовательно, дашборды (dashy/homepage/homarr) — последними;
  * ошибка одного не прерывает остальные;
  * повторный запуск пропускает уже созданные контейнеры;
  * после установки Dashy конфиг дашборда берётся из репозитория samohosting
    и ссылки подставляются на реальные IP контейнеров.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

STATE_DIR = Path("/var/lib/samohosting_installer")
STATE_FILE = STATE_DIR / "install-state.json"
CANCEL_FILE = STATE_DIR / "cancel.request"
CANCEL = threading.Event()
_ACTIVE_PROCS: dict[int, subprocess.Popen] = {}
_PROCS_LOCK = threading.Lock()
LOG_DIR = STATE_DIR / "logs"
CONTAINERS_FILE = STATE_DIR / "containers.json"
CATALOG_FILE = STATE_DIR / "catalog.json"
RAW_BASE = "https://raw.githubusercontent.com/community-scripts/ProxmoxVE"
CORE_URL = os.environ.get("SELFHOST_CORE_URL", "https://raw.githubusercontent.com/community-scripts/core/6b1b68b60ce0bac79e7336454f4d04f7cbfb7e32")
DIAGNOSTICS_FILE = Path("/usr/local/community-scripts/diagnostics")
HELPER_BIN_DIR = Path("/opt/samohosting_installer/bin")
CURL_HOME_DIR = HELPER_BIN_DIR / "curl-home"
# Конфиг для curl, который наследуют upstream-скрипты: при обрывах TLS/сети
# (curl error 35/28/56) скачивание повторяется, а не валит установку.
CURL_RC = """retry = 4
retry-all-errors
retry-delay = 2
connect-timeout = 15
"""
WHIPTAIL_STUB = r"""#!/bin/bash
# Заглушка whiptail для неинтерактивной автоустановки Community Scripts.
# Предупреждения/msgbox просто закрываем, на вопрос о диагностике отвечаем "нет",
# остальные вопросы в unattended-режиме не должны появляться.
printf '%s %s\n' "$(date -Is)" "$*" >>/var/lib/samohosting_installer/logs/whiptail.log 2>/dev/null || true
case " $* " in
  *" --msgbox "*|*" --infobox "*) exit 0 ;;
  *" --yesno "*)
    case "$*" in
      *Diagnostics*|*diagnostics*) exit 1 ;;
      *) exit 0 ;;
    esac
    ;;
  *) exit 1 ;;
esac
"""
DASHBOARD_CONF_URL = os.environ.get(
    "SELFHOST_DASHBOARD_CONF",
    "https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/"
    "main/dashboard-config/conf.yml",
)
DASHBOARD_APPS = {"dashy", "homepage", "homarr"}
APP_PORTS = {
    "alpine-nextcloud": 443,
    "linkwarden": 3000,
    "npmplus": 81,
    "adguard": 3000,
    "uptimekuma": 3001,
    "jellyfin": 8096,
    "runtipi": 80,
    "dockge": 5001,
    "qbittorrent": 8090,
    "dashy": 4000,
    "immich": 2283,
    "homepage": 3000,
    "homarr": 7575,
    "nextexplorer": 3000,
    "onlyoffice": 8083,
    "dokploy": 3000,
    "komodo": 9120,
    "silverbullet": 3000,
    "apache-tomcat": 8080,
    "iventoy": 26000,
    "paperless-gpt": 8080,
    # VM-приложения: веб-интерфейс после установки (если известен).
    "haos-vm": 8123,
    "pimox-haos-vm": 8123,
    "openwrt-vm": 80,
    "truenas-vm": 80,
    "umbrel-os-vm": 80,
    "zimaos-vm": 80,
    "unifi-os-server-vm": 11443,
    "nextcloud-vm": 443,
    "owncloud-vm": 443,
}
APP_SCHEMES = {
    "alpine-nextcloud": "https",
    "npmplus": "https",
    "unifi-os-server-vm": "https",
    "nextcloud-vm": "https",
    "owncloud-vm": "https",
}
VM_REQUIRED_ARCH = {"pimox-haos-vm": "arm64"}
VM_MANUAL_APPS = {
    "nextcloud-vm", "owncloud-vm", "truenas-vm", "umbrel-os-vm", "zimaos-vm",
}
CTID_START, CTID_END = 200, 250

# Общая папка: каталог на хосте PVE и точки монтирования в LXC.
UPTIME_KUMA_JS = r"""#!/usr/bin/env node
/* Настройка Uptime Kuma через её socket.io API (версия 2.x).
 * Payload: JSON в stdin {url, username, password, monitors:[...]}.
 * Идемпотентно: уже существующие проверки (по URL или host:port) не дублируются.
 */
const { readFileSync } = require("fs");
const { io } = require("/opt/uptime-kuma/node_modules/socket.io-client");

const cfg = JSON.parse(readFileSync(0, "utf8"));
const url = cfg.url || "http://127.0.0.1:3001";

function call(socket, event, ...args) {
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error(`${event}: таймаут`)), 20000);
        socket.emit(event, ...args, (res) => {
            clearTimeout(timer);
            resolve(res);
        });
    });
}

function keyOf(monitor) {
    if (monitor.type === "http" || monitor.type === "keyword") {
        return `http:${monitor.url || ""}`;
    }
    return `net:${monitor.hostname || ""}:${monitor.port || ""}`;
}

(async () => {
    const socket = io(url, {
        transports: ["polling"],
        reconnection: false,
        timeout: 15000,
    });
    await new Promise((resolve, reject) => {
        socket.once("connect", resolve);
        socket.once("connect_error", reject);
    });

    try {
        const needSetup = await call(socket, "needSetup");
        if (needSetup === true) {
            const res = await call(socket, "setup", cfg.username, cfg.password);
            if (!res.ok) throw new Error(`setup: ${res.msg}`);
        }
        const login = await call(socket, "login", {
            username: cfg.username,
            password: cfg.password,
            token: "",
        });
        if (!login.ok) throw new Error(`login: ${login.msg}`);

        const monitorsPromise = new Promise((resolve) => {
            const timer = setTimeout(() => resolve([]), 5000);
            socket.once("monitorList", (list) => {
                clearTimeout(timer);
                resolve(Object.values(list || {}));
            });
        });
        await call(socket, "getMonitorList");
        const monitors = await monitorsPromise;

        const existing = new Set(monitors.map(keyOf));
        const added = [];
        for (const monitor of cfg.monitors) {
            const key = keyOf(monitor);
            if (existing.has(key)) continue;
            const res = await call(socket, "add", monitor);
            if (!res.ok) throw new Error(`add ${monitor.name}: ${res.msg}`);
            existing.add(key);
            added.push(monitor.name);
        }
        process.stdout.write(JSON.stringify({ ok: true, added, total: cfg.monitors.length }));
    } finally {
        socket.close();
    }
})().catch((err) => {
    process.stderr.write(String(err.message || err) + "\n");
    process.exit(1);
});"""

KUMA_APIKEY_JS = r"""#!/usr/bin/env node
const { readFileSync } = require("fs");
const { io } = require("/opt/uptime-kuma/node_modules/socket.io-client");
const cfg = JSON.parse(readFileSync(0, "utf8"));
const url = cfg.url || "http://127.0.0.1:3001";
const socket = io(url, { transports: ["polling"], reconnection: false, timeout: 15000 });
function call(event, ...args) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`${event}: timeout`)), 20000);
    socket.emit(event, ...args, (res) => { clearTimeout(timer); resolve(res); });
  });
}
let knownKeys = [];
socket.on("apiKeyList", (list) => { knownKeys = Array.isArray(list) ? list : []; });
(async () => {
  await new Promise((resolve, reject) => {
    socket.once("connect", resolve);
    socket.once("connect_error", reject);
  });
  const login = await call("login", { username: cfg.username, password: cfg.password, token: "" });
  if (!login.ok) throw new Error(`login: ${login.msg}`);
  try {
    await call("getAPIKeyList");
    await new Promise((resolve) => setTimeout(resolve, 300));
    for (const key of knownKeys) {
      if (key && key.name === cfg.name) await call("deleteAPIKey", key.id);
    }
  } catch (err) { /* ignore cleanup errors */ }
  const res = await call("addAPIKey", { name: cfg.name, expires: null, active: 1 });
  if (!res.ok) throw new Error(`addAPIKey: ${res.msg}`);
  process.stdout.write(JSON.stringify({ ok: true, key: res.key, keyID: res.keyID }));
})().catch((err) => {
  process.stderr.write(String(err.message || err) + "\n");
  process.exitCode = 1;
}).finally(() => socket.close());
"""

KUMA_API_KEY_FILE = STATE_DIR / "kuma-api-key"
IP_BASE_FILE = "/etc/samohosting_installer/ip.base"
IP_POOL_FILE = "/etc/samohosting_installer/ip.pool"
DOMAIN_FILE = "/etc/samohosting_installer/domain"
CREDENTIALS_HOST_DIR = Path("/mnt/credentials")
CREDENTIALS_PUBLIC_TXT = CREDENTIALS_HOST_DIR / "credentials.txt"
SHARE_HOST_PATH = "/mnt/smb_share"
SHARE_CT_PATH = "/srv/smb_share"              # том Samba-CT на local-lvm (данные шары)
# nextExplorer сам показывает все реальные каталоги внутри VOLUME_ROOT=/mnt:
# достаточно создать папку в /mnt CT, без bind/сервисов/симлинков.
NEXTEXPLORER_LOCAL_NAME = "nextExplorer_CT_local_folder"
NEXTEXPLORER_LOCAL_FOLDER = f"/mnt/{NEXTEXPLORER_LOCAL_NAME}"
SHARE_VOLUME_GB = int(os.environ.get("SELFHOST_SHARE_VOLUME_GB", "32"))
SHARE_APPS = {"runtipi", "dockge", "jellyfin", "qbittorrent",
              "nextexplorer"}
SAMBA_STACK_DIR = "/opt/stacks/samba"          # DOCKGE_STACKS_DIR в addon-контейнере
DOCKGE_STACKS_DIR = "/opt/stacks"              # то же для Dockge-CT (conf2 → /compose/<stack>)
SAMBA_IMAGE = "dockerhub.timeweb.cloud/dperson/samba"
SMB_HOST_CREDS = "/etc/samohosting_installer/smb-share.credentials"
SMB_MOUNT_SCRIPT = "/usr/local/sbin/selfhost-smb-mount.sh"
SMB_MOUNT_UNIT = "/etc/systemd/system/selfhost-smb-mount.service"
SMB_MOUNT_LOG = "/var/log/selfhost-smb-mount.log"
SAMBA_STACK_SCRIPT_CT = "/usr/local/sbin/selfhost-samba-stack-up.sh"
INSTALL_TIMEOUT = int(os.environ.get("SELFHOST_INSTALL_TIMEOUT", "1800"))
INSTALL_RETRY_ATTEMPTS = 4
INSTALL_RETRY_DELAY = int(os.environ.get("SELFHOST_INSTALL_RETRY_DELAY", "8"))
STATE_LOCK = threading.RLock()
DATA_LOCK = threading.RLock()
JSON_LOCK = threading.RLock()

PROGRESS_MARKERS = [
    ("completed successfully", 97, "завершение"),
    ("setup has been successfully initialized", 97, "завершение"),
    ("creating service", 92, "настройка сервиса"),
    ("docker compose", 88, "запуск контейнеров"),
    ("pulling", 84, "загрузка образов"),
    ("installing machine-learning", 86, "машинное обучение"),
    ("uv sync", 87, "машинное обучение"),
    ("pnpm", 78, "сборка приложения"),
    ("building", 82, "сборка приложения"),
    ("setup nodejs", 72, "установка Node.js"),
    ("installing ", 60, "установка приложения"),
    ("installing dependencies", 35, "зависимости"),
    ("updating", 25, "обновление ОС"),
    ("downloading", 15, "загрузка шаблона"),
    ("creating a", 8, "создание контейнера"),
]


def detect_progress(log_path: Path, last: int) -> tuple[int, str]:
    try:
        text = log_path.read_text(errors="replace")[-8000:].lower()
    except Exception:
        text = ""
    pct, phase = last, "установка"
    for marker, value, label in PROGRESS_MARKERS:
        if marker in text and value >= pct:
            pct, phase = value, label
    return min(96, pct), phase


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class InstallCancelled(Exception):
    """Пользователь отменил установку из Wizard (режим просмотра логов)."""


def _kill_proc_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.send_signal(sig)
        except Exception:
            pass


def run_cancelable(cmd, *, input=None, text=False, env=None, stdout=None,
                   stderr=None, capture_output=False, timeout=None):
    """subprocess.run с отслеживанием процесса для ручной отмены.

    Дочерний процесс запускается в отдельной сессии, чтобы watcher мог
    погасить всю группу (timeout + bash + upstream-скрипты) при отмене.
    """
    if CANCEL.is_set():
        raise InstallCancelled()
    kwargs = {}
    if input is not None:
        kwargs["stdin"] = subprocess.PIPE
    if capture_output:
        kwargs["stdout"] = subprocess.PIPE
        kwargs["stderr"] = subprocess.PIPE
    else:
        if stdout is not None:
            kwargs["stdout"] = stdout
        if stderr is not None:
            kwargs["stderr"] = stderr
    proc = subprocess.Popen(cmd, text=text, env=env,
                            start_new_session=True, **kwargs)
    with _PROCS_LOCK:
        _ACTIVE_PROCS[proc.pid] = proc
    out = err = None
    try:
        try:
            out, err = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_proc_group(proc, signal.SIGTERM)
            time.sleep(1)
            _kill_proc_group(proc, signal.SIGKILL)
            try:
                proc.communicate(timeout=10)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            raise
    finally:
        with _PROCS_LOCK:
            _ACTIVE_PROCS.pop(proc.pid, None)
    if CANCEL.is_set():
        _kill_proc_group(proc, signal.SIGKILL)
        raise InstallCancelled()
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def cancel_watcher(stop_event: threading.Event) -> None:
    """Следит за файлом cancel.request и гасит активные установки."""
    while not stop_event.wait(0.3):
        if CANCEL_FILE.exists() or CANCEL.is_set():
            break
    else:
        return
    CANCEL.set()
    with _PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.values())
    for proc in procs:
        _kill_proc_group(proc, signal.SIGTERM)
    deadline = time.time() + 2.0
    while time.time() < deadline:
        with _PROCS_LOCK:
            if not _ACTIVE_PROCS:
                return
        stop_event.wait(0.1)
    with _PROCS_LOCK:
        procs = list(_ACTIVE_PROCS.values())
    for proc in procs:
        _kill_proc_group(proc, signal.SIGKILL)


def write_state(data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    with STATE_LOCK:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, STATE_FILE)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    with JSON_LOCK:
        tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, path)


def pct_status(ctid: int) -> str | None:
    result = subprocess.run(["pct", "status", str(ctid)],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.startswith("status:"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def pct_exec(ctid: int, *cmd: str, timeout: int = 15) -> str:
    try:
        result = subprocess.run(["pct", "exec", str(ctid), "--", *cmd],
                                capture_output=True, text=True, timeout=timeout)
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def container_ip(ctid: int) -> str | None:
    out = pct_exec(ctid, "hostname", "-I")
    for addr in out.split():
        if addr and not addr.startswith("127.") and ":" not in addr:
            return addr
    # Alpine/busybox hostname может не поддерживать -I: читаем адрес через ip.
    out = pct_exec(
        ctid, "sh", "-c",
        "ip -4 -o addr show eth0 2>/dev/null | "
        "awk '{print $4}' | cut -d/ -f1",
        timeout=10,
    )
    for addr in out.split():
        if addr and not addr.startswith("127.") and ":" not in addr:
            return addr
    return None


def qm_status(vmid: int) -> str | None:
    try:
        result = subprocess.run(["qm", "status", str(vmid)],
                                capture_output=True, text=True, timeout=15)
    except Exception:
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        if line.startswith("status:"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def cleanup_orphan_ct_lvs(ctid: int) -> None:
    """Удаляет тонкие тома vm-<ctid>-disk-*, оставшиеся от сбоя/таймаута.

    Иначе upstream core видит LV в validate_container_id, считает CTID занятым
    и молча создаёт контейнер под другим ID — движок теряет его при очистке.
    """
    try:
        out = subprocess.run(["lvs", "--noheadings", "-o", "vg_name,lv_name"],
                             capture_output=True, text=True, timeout=20).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) != 2:
                continue
            vg, lv = parts
            if re.match(rf"^vm-{ctid}-disk-\d+$", lv):
                subprocess.run(["/sbin/lvremove", "-f", f"/dev/{vg}/{lv}"],
                               capture_output=True, timeout=60)
    except Exception:
        pass


def cleanup_failed_ct(ctid: int, ip: str | None = None) -> tuple[bool, str]:
    """Удаляет CT, созданный в рамках неудачной установки."""
    try:
        status = pct_status(ctid)
        if status is None:
            cleanup_orphan_ct_lvs(ctid)
            if ip:
                clear_neighbor(ip)
            return True, ""
        if status == "running":
            subprocess.run(["pct", "stop", str(ctid)],
                           capture_output=True, timeout=120)
        result = subprocess.run(
            ["pct", "destroy", str(ctid), "--force", "1",
             "--destroy-unreferenced-disks", "1"],
            capture_output=True, text=True, timeout=120,
        )
        cleanup_orphan_ct_lvs(ctid)
        if pct_status(ctid) is None:
            if ip:
                clear_neighbor(ip)
            return True, f"созданный CT {ctid} удалён после сбоя"
        detail = clean_error((result.stderr or result.stdout)[-200:])
        return False, f"не удалось удалить CT {ctid}: {detail}"
    except Exception as exc:
        return False, f"не удалось удалить CT {ctid}: {exc}"


def cleanup_failed_vm(vmid: int) -> tuple[bool, str]:
    """Удаляет VM, созданную в рамках неудачной установки."""
    try:
        status = qm_status(vmid)
        if status is None:
            return True, ""
        if status == "running":
            subprocess.run(["qm", "stop", str(vmid)],
                           capture_output=True, timeout=120)
        result = subprocess.run(
            ["qm", "destroy", str(vmid), "--destroy-unreferenced-disks", "1"],
            capture_output=True, text=True, timeout=120,
        )
        if qm_status(vmid) is None:
            return True, f"созданная VM {vmid} удалена после сбоя"
        detail = clean_error((result.stderr or result.stdout)[-200:])
        return False, f"не удалось удалить VM {vmid}: {detail}"
    except Exception as exc:
        return False, f"не удалось удалить VM {vmid}: {exc}"


def vm_config(vmid: int) -> str:
    try:
        return subprocess.run(["qm", "config", str(vmid)],
                              capture_output=True, text=True,
                              timeout=15).stdout
    except Exception:
        return ""


def vm_ip(vmid: int) -> str | None:
    """IP гостя: через qemu-guest-agent, иначе по MAC из ARP-таблицы хоста."""
    try:
        result = subprocess.run(
            ["qm", "guest", "cmd", str(vmid), "network-get-interfaces"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout)
            if isinstance(data, dict):
                data = data.get("result") or data.get("return") or []
            for iface in data if isinstance(data, list) else []:
                if not isinstance(iface, dict):
                    continue
                if (iface.get("name") or "").lower() in ("lo", "loopback"):
                    continue
                for addr in iface.get("ip-addresses") or []:
                    ip = (addr or {}).get("ip-address", "")
                    kind = (addr or {}).get("ip-address-type", "")
                    if kind == "ipv4" and ip and not ip.startswith(("127.", "169.254.")):
                        return ip
    except Exception:
        pass
    # fallback: MAC из net0 -> ip neigh
    mac = ""
    for line in vm_config(vmid).splitlines():
        if line.startswith("net0:"):
            match = re.search(r"(?:[a-z0-9-]+)=([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})",
                              line)
            if match:
                mac = match.group(1).lower()
            break
    if mac:
        try:
            out = subprocess.run(["ip", "neigh", "show"],
                                 capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                match = re.match(r"^(\d+\.\d+\.\d+\.\d+)\b.*\blladdr\s+([0-9a-f:]+)",
                                 line.strip(), re.I)
                if match and match.group(2).lower() == mac:
                    return match.group(1)
        except Exception:
            pass
    return None


def host_arch() -> str:
    try:
        return subprocess.run(["dpkg", "--print-architecture"],
                              capture_output=True, text=True, timeout=10
                              ).stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def default_bridge() -> str:
    try:
        route = subprocess.run(["ip", "-4", "route", "show", "default"],
                               capture_output=True, text=True, timeout=10).stdout
        match = re.search(r"\bdev\s+(\S+)", route)
        if match:
            return match.group(1)
    except Exception:
        pass
    return "vmbr0"


def active_storages(content: str) -> list[str]:
    try:
        result = subprocess.run(["pvesm", "status", "-content", content],
                                capture_output=True, text=True, timeout=15)
    except Exception:
        return []
    names = []
    for line in result.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "active":
            names.append(parts[0])
    return names


def pick_storage(content: str, preferred: str) -> str:
    names = active_storages(content)
    if preferred in names:
        return preferred
    return names[0] if names else preferred


def used_ids(containers: dict, reserved: set[int] | None = None) -> set[int]:
    used = set(reserved or set())
    for info in containers.values():
        if not isinstance(info, dict):
            continue
        for key in ("ctid", "vmid"):
            value = info.get(key)
            if value:
                try:
                    used.add(int(value))
                except (TypeError, ValueError):
                    pass
    return used


def ensure_share_dir() -> None:
    """Каталог-точка монтирования на хосте; данные лежат в Samba-CT по CIFS."""
    path = Path(SHARE_HOST_PATH)
    path.mkdir(parents=True, exist_ok=True)
    try:
        # 0777 — чтобы писали qBittorrent, Dockge/Samba и nextExplorer
        # (у каждого свой uid внутри LXC). На смонтированном CIFS это no-op.
        os.chmod(path, 0o777)
    except OSError:
        pass


def write_host_file(path: str, content: str, mode: int = 0o644) -> None:
    """Атомарно пишет файл на хосте (движок — единственный, кто меняет хост)."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, target)


def write_ct_file(ctid: int, path: str, content: str,
                  mode: int = 0o644) -> tuple[bool, str]:
    """Записывает файл внутрь CT через pct exec (идемпотентно)."""
    current = subprocess.run(
        ["pct", "exec", str(ctid), "--", "cat", path],
        capture_output=True, text=True,
    )
    if current.returncode == 0 and current.stdout == content:
        pct_exec(ctid, "chmod", f"{mode:o}", path, timeout=10)
        return True, "без изменений"
    pct_exec(ctid, "mkdir", "-p", str(Path(path).parent), timeout=15)
    write = subprocess.run(
        ["pct", "exec", str(ctid), "--", "sh", "-c", f"cat > {path}"],
        input=content, text=True, capture_output=True,
    )
    if write.returncode != 0:
        return False, clean_error((write.stderr or write.stdout)[-300:])
    pct_exec(ctid, "chmod", f"{mode:o}", path, timeout=10)
    return True, "записан"


def mount_bind(ctid: int, host_path: str, target: str) -> tuple[bool, str]:
    """Пробрасывает каталог хоста в контейнер (идемпотентно)."""
    config = subprocess.run(["pct", "config", str(ctid)],
                            capture_output=True, text=True).stdout
    for line in config.splitlines():
        if line.startswith("mp") and f"mp={target}" in line:
            return True, "уже смонтирован"
    used = {int(match.group(1)) for match in re.finditer(r"^mp(\d+):", config, re.M)}
    index = 0
    while index in used:
        index += 1
    if pct_status(ctid) == "running":
        pct_exec(ctid, "mkdir", "-p", target)
    result = subprocess.run(
        ["pct", "set", str(ctid), f"-mp{index}",
         f"{host_path},mp={target}"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip()[-160:]
    return True, "смонтирован"


def mount_share(ctid: int, target: str = SHARE_HOST_PATH) -> tuple[bool, str]:
    """Пробрасывает /mnt/smb_share хоста (CIFS-монт из Samba-CT) в контейнер."""
    ensure_share_dir()
    return mount_bind(ctid, SHARE_HOST_PATH, target)


def ensure_credentials_dir() -> None:
    CREDENTIALS_HOST_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CREDENTIALS_HOST_DIR, 0o755)


def mount_credentials_dir(ctid: int) -> tuple[bool, str]:
    """Каталог с паролями виден только nextExplorer (не в SMB-шаре)."""
    ensure_credentials_dir()
    return mount_bind(ctid, str(CREDENTIALS_HOST_DIR), str(CREDENTIALS_HOST_DIR))


CREDENTIAL_ORDER = ["qbittorrent", "uptimekuma", "samba", "onlyoffice"]
CREDENTIAL_NAMES = {
    "qbittorrent": "qBittorrent",
    "uptimekuma": "Uptime Kuma",
    "samba": "SMB Share",
    "onlyoffice": "ONLYOFFICE",
}
CREDENTIAL_NAME_TO_APP = {name: app for app, name in CREDENTIAL_NAMES.items()}


def read_credentials() -> dict:
    """Читает единственный файл доступов /mnt/credentials/credentials.txt."""
    result = {}
    try:
        text = CREDENTIALS_PUBLIC_TXT.read_text(encoding="utf-8")
    except OSError:
        return result
    pattern = re.compile(
        r"^(?P<name>[^:]+):\s*(?:логин|пользователь)\s+(?P<login>\S+)"
        r"\s*/\s*пароль\s+(?P<password>\S+)(?P<rest>.*)$")
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        name = match.group("name").strip()
        app = CREDENTIAL_NAME_TO_APP.get(name)
        if not app:
            continue
        url = ""
        url_match = re.search(r"\[([^\]]+)\]\s*$", match.group("rest") or "")
        if url_match:
            url = url_match.group(1).strip()
        result[app] = {
            "app": app,
            "name": name,
            "login": match.group("login"),
            "password": match.group("password"),
            "url": url,
        }
    oo_match = re.search(
        r"^ONLYOFFICE:\s*URL\s+(?P<url>\S+)\s*/\s*(?:JWT-)?секрет\s+"
        r"(?P<secret>\S+)\s*$", text, re.M)
    if oo_match:
        result["onlyoffice"] = {
            "app": "onlyoffice",
            "name": "ONLYOFFICE",
            "url": oo_match.group("url"),
            "secret": oo_match.group("secret"),
        }
    return result


def samba_dockge_url() -> str:
    """URL страницы стека samba в Dockge Samba-CT (если уже известен)."""
    try:
        containers = load_json(CONTAINERS_FILE, {})
    except Exception:
        containers = {}
    info = (containers or {}).get("samba") or {}
    url = str(info.get("url") or "").strip()
    if url:
        return url
    ip = str(info.get("ip") or "").strip()
    if ip:
        return f"http://{ip}:5001/compose/samba"
    return "http://<samba-ct-ip>:5001/compose/samba"


CREDENTIAL_DIVIDER_WIDTH = 100


def credential_divider(title: str, width: int = CREDENTIAL_DIVIDER_WIDTH) -> str:
    """Делитель блока с заголовком по центру строки фиксированной ширины."""
    title = title.strip()
    if len(title) + 2 > width:
        title = title[:max(0, width - 2)]
    left = (width - len(title)) // 2
    right = width - len(title) - left
    return "-" * left + title + "-" * right


def service_port(app_id: str, info: dict | None) -> int | None:
    """Порт сервиса для списка адресов: из URL, APP_PORTS или SMB 445."""
    if app_id == "samba":
        return 445
    url = str((info or {}).get("url") or "")
    match = re.match(r"^https?://[^/:]+:(\d+)(?:/|$)", url)
    if match:
        return int(match.group(1))
    port = APP_PORTS.get(app_id)
    return int(port) if port else None


def credential_ip_sort_key(ip: str) -> tuple:
    """Ключ сортировки IP-адресов по октетам (нечисловые — в конец)."""
    parts = []
    for part in str(ip).split("."):
        parts.append(int(part) if part.isdigit() else 999)
    return tuple(parts)


def write_credentials(creds: dict, containers: dict | None = None,
                      catalog: dict | None = None) -> None:
    """Пишет единственный файл доступов (без дублей и служебного текста)."""
    if containers is None:
        try:
            containers = load_json(CONTAINERS_FILE, {})
        except Exception:
            containers = {}
    if catalog is None:
        try:
            catalog = load_json(CATALOG_FILE, {})
        except Exception:
            catalog = {}
    catalog_names = {
        app.get("id"): app.get("name")
        for app in (catalog or {}).get("apps", [])
        if isinstance(app, dict) and app.get("id") and app.get("name")
    }
    ip_entries = []
    for app_id, info in (containers or {}).items():
        if not isinstance(info, dict):
            continue
        ip = str(info.get("ip") or "").strip()
        if not ip:
            continue
        name = (catalog_names.get(app_id) or CREDENTIAL_NAMES.get(app_id)
                or app_id)
        port = service_port(app_id, info)
        address = f"{ip}:{port}" if port else ip
        ip_entries.append((name, ip, address))
    ip_entries.sort(key=lambda item: (credential_ip_sort_key(item[1]),
                                      item[0].lower()))

    lines = ["Доступы Proxmox Samohosting Edition v 2.0", ""]
    if ip_entries:
        lines += [
            credential_divider("РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ"),
            "Рекомендуем закрепить на вашем сетевом оборудовании следующие адреса и порты:",
        ]
        lines += [f"{name} — {address}" for name, _, address in ip_entries]
        lines.append("")
    lines.append(credential_divider("ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ"))
    for app in CREDENTIAL_ORDER:
        item = creds.get(app)
        if app == "onlyoffice":
            if not isinstance(item, dict) or not item.get("secret") \
                    or not item.get("url"):
                continue
            lines.append(
                f"ONLYOFFICE: URL {item['url']} / JWT-секрет {item['secret']}")
            continue
        if not item or not item.get("password"):
            continue
        login = item.get("login") or item.get("user") or ""
        if app == "samba":
            line = f"SMB Share: пользователь {login} / пароль {item['password']}"
        else:
            line = (f"{CREDENTIAL_NAMES[app]}: логин {login} / пароль "
                    f"{item['password']}")
        if item.get("url"):
            line += f"  [{item['url']}]"
        lines.append(line)
    lines += [
        "",
        credential_divider("SMB"),
        "Для подключения SMB к PVE-хосту используйте логин и пароль из строки SMB Share.",
        "На PVE-хосте для подключения SMB создан сервис selfhost-smb-mount.service.",
        f"Сменить логин/пароль SMB на PVE-хосте: nano {CREDENTIALS_PUBLIC_TXT}",
        "",
        "Чтобы изменить пароль SMB Share:",
        f"1. Откройте Dockge Samba-CT: {samba_dockge_url()}",
        "2. Остановите контейнер samba.",
        "3. Измените настройки: смените пароль в command (-u \"samohosting;<пароль>\") и сохраните.",
        "4. Запустите стек.",
    ]
    oo = creds.get("onlyoffice")
    if isinstance(oo, dict) and oo.get("url") and oo.get("secret"):
        lines += [
            "",
            credential_divider("ONLYOFFICE"),
            "ONLYOFFICE — сервер документов; URL и JWT-секрет выше можно",
            "использовать для подключения других приложений",
            "(переменные ONLYOFFICE_URL и ONLYOFFICE_SECRET).",
        ]
        oo_info = containers.get("onlyoffice") or {}
        ne_info = containers.get("nextexplorer") or {}
        oo_ctid = oo_info.get("ctid")
        ne_ctid = ne_info.get("ctid")
        if oo_ctid and ne_ctid:
            lines += [
                "",
                "Как отключить интеграцию ONLYOFFICE в nextExplorer:",
                f"1. Остановите и удалите контейнер ONLYOFFICE (CT {oo_ctid}):",
                f"   pct stop {oo_ctid}",
                f"   pct destroy {oo_ctid}",
                f"2. В контейнере nextExplorer (CT {ne_ctid}) откройте "
                f"{ONLYOFFICE_ENV_PATH}:",
                f"   pct exec {ne_ctid} -- nano {ONLYOFFICE_ENV_PATH}",
                "3. Закомментируйте строки (добавьте # в начало):",
                f"   # ONLYOFFICE_URL={oo['url']}",
                f"   # ONLYOFFICE_SECRET={oo['secret']}",
                "   # ONLYOFFICE_LANG=ru",
                "   # ONLYOFFICE_FORCE_SAVE=true",
                "4. Перезапустите nextExplorer:",
                f"   pct exec {ne_ctid} -- systemctl restart nextexplorer",
            ]
    content = "\n".join(lines).rstrip() + "\n"
    ensure_credentials_dir()
    tmp = CREDENTIALS_PUBLIC_TXT.with_suffix(".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, CREDENTIALS_PUBLIC_TXT)

QB_PATH_SCRIPT = r"""
from pathlib import Path
path = Path("/root/.config/qBittorrent/qBittorrent.conf")
path.parent.mkdir(parents=True, exist_ok=True)
text = path.read_text() if path.exists() else ""

def set_key(text, section, key, value):
    header = f"[{section}]"
    lines = text.splitlines()
    out, inside, done = [], False, False
    for line in lines:
        stripped = line.strip()
        if inside and stripped.startswith("[") and stripped != header:
            if not done:
                out.append(f"{key}={value}")
                done = True
            inside = False
        if stripped == header:
            inside = True
            out.append(line)
            continue
        if inside and line.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
            continue
        out.append(line)
    if not done:
        if header not in text:
            out.extend(["", header])
        out.append(f"{key}={value}")
    return "\n".join(out) + "\n"

text = set_key(text, "BitTorrent", "Session\\DefaultSavePath", "/mnt/smb_share")
text = set_key(text, "BitTorrent", "Session\\TempPath", "/mnt/smb_share/tmp")
text = set_key(text, "BitTorrent", "Session\\TempPathEnabled", "false")
path.write_text(text)
"""


def configure_qbittorrent(ctid: int) -> tuple[bool, str]:
    """Ставит путь загрузок qBittorrent в общую папку (правкой конфига)."""
    # В helper-скрипте пароль в creds не совпадает с хешем в конфиге,
    # поэтому WebUI API не используем: пишем настройку при остановленной службе.
    pct_exec(ctid, "systemctl", "stop", "qbittorrent-nox", timeout=30)
    write = subprocess.run(
        ["pct", "exec", str(ctid), "--", "sh", "-c",
         "cat > /tmp/qb-set-path.py"],
        input=QB_PATH_SCRIPT, text=True, capture_output=True,
    )
    if write.returncode != 0:
        return False, "не удалось записать настройку"
    run = subprocess.run(
        ["pct", "exec", str(ctid), "--", "python3", "/tmp/qb-set-path.py"],
        capture_output=True, text=True,
    )
    pct_exec(ctid, "systemctl", "start", "qbittorrent-nox", timeout=30)
    if run.returncode != 0:
        return False, clean_error(run.stderr or run.stdout)
    check = pct_exec(ctid, "grep", "-c", "DefaultSavePath=/mnt/smb_share",
                     "/root/.config/qBittorrent/qBittorrent.conf")
    if check.strip() != "1":
        return False, "путь загрузок не сохранился"
    return True, "загрузки → /mnt/smb_share"


def network_params(ctid: int) -> dict | None:
    """Шлюз, префикс и подсеть из net0 контейнера и адресов хоста."""
    config = subprocess.run(["pct", "config", str(ctid)],
                            capture_output=True, text=True).stdout
    net = re.search(r"^net0: (.*)$", config, re.M)
    if not net:
        return None
    bridge_match = re.search(r"bridge=([^,]+)", net.group(1))
    bridge = bridge_match.group(1) if bridge_match else "vmbr0"
    route = subprocess.run(["ip", "-4", "route", "show", "default"],
                           capture_output=True, text=True).stdout
    gw_match = re.search(r"via (\d+\.\d+\.\d+\.\d+)", route)
    addr = subprocess.run(["ip", "-4", "-o", "addr", "show", bridge],
                          capture_output=True, text=True).stdout
    addr_match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", addr)
    if not addr_match:
        return None
    host_ip = addr_match.group(1)
    return {
        "gateway": gw_match.group(1) if gw_match else None,
        "prefix": int(addr_match.group(2)),
        "network": host_ip.rsplit(".", 1)[0],
        "host_last": int(host_ip.split(".")[-1]),
    }


def host_network_params(bridge: str = "vmbr0") -> dict | None:
    """Сеть/шлюз/префикс/DNS хоста — для статического IP ещё до создания CT."""
    route = subprocess.run(["ip", "-4", "route", "show", "default"],
                           capture_output=True, text=True).stdout
    gw_match = re.search(r"via (\d+\.\d+\.\d+\.\d+)", route)
    dev_match = re.search(r"\bdev (\S+)", route)
    if dev_match:
        bridge = dev_match.group(1)
    addr = subprocess.run(["ip", "-4", "-o", "addr", "show", bridge],
                          capture_output=True, text=True).stdout
    addr_match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", addr)
    if not addr_match:
        return None
    host_ip = addr_match.group(1)
    gateway = gw_match.group(1) if gw_match else None
    dns = gateway
    try:
        for line in Path("/etc/resolv.conf").read_text(encoding="utf-8").splitlines():
            match = re.match(r"\s*nameserver\s+(\d+\.\d+\.\d+\.\d+)\s*$", line)
            if match:
                dns = match.group(1)
                break
    except OSError:
        pass
    return {
        "gateway": gateway,
        "prefix": int(addr_match.group(2)),
        "network": host_ip.rsplit(".", 1)[0],
        "host_last": int(host_ip.split(".")[-1]),
        "dns": dns,
    }


def clear_neighbor(ip: str) -> None:
    """Убирает ARP-запись освобождённого CT, чтобы она не блокировала пул."""
    try:
        out = subprocess.run(["ip", "neigh", "show", ip],
                             capture_output=True, text=True).stdout
        dev_match = re.search(r"\bdev (\S+)", out)
        dev = dev_match.group(1) if dev_match else "vmbr0"
        subprocess.run(["ip", "neigh", "del", ip, "dev", dev],
                       capture_output=True, timeout=10)
    except Exception:
        pass


def reserve_static_ip(ctid: int, containers: dict,
                      reserved_ips: set[str]) -> dict:
    """Выбирает свободный IP из пула до создания CT (var_net/var_gateway)."""
    params = host_network_params()
    if not params or not params.get("gateway"):
        raise RuntimeError("не удалось определить сеть/шлюз для статического IP")
    used = set(reserved_ips)
    for info in containers.values():
        if isinstance(info, dict) and info.get("ip"):
            used.add(info["ip"])
    base = pool_base_last()
    candidates = ip_pool_candidates(base)
    preferred = ctid if ctid in candidates else candidates[0]
    order = [preferred] + [x for x in candidates if x != preferred]
    for last in order:
        if not 1 <= last <= 254 or last == params["host_last"]:
            continue
        ip = f"{params['network']}.{last}"
        if ip == params.get("gateway"):
            continue
        if ip in used or not ip_is_free(ip):
            continue
        reserved_ips.add(ip)
        return {
            "ip": ip,
            "prefix": params["prefix"],
            "gateway": params["gateway"],
            "dns": params.get("dns") or params["gateway"],
        }
    raise RuntimeError("нет свободных адресов в пуле")


def add_net_env(env: dict, net_alloc: dict | None) -> None:
    if not net_alloc:
        return
    env["var_net"] = f"{net_alloc['ip']}/{net_alloc['prefix']}"
    env["var_gateway"] = net_alloc["gateway"]
    if net_alloc.get("dns"):
        env["var_ns"] = net_alloc["dns"]


def pool_base_last() -> int:
    raw = ""
    try:
        raw = Path(IP_BASE_FILE).read_text().strip()
    except OSError:
        raw = os.environ.get("SELFHOST_IP_BASE", "").strip()
    match = re.search(r"(?:^|\.)(\d+)$", raw)
    return int(match.group(1)) if match else 200


def ip_pool_candidates(base: int) -> list[int]:
    """Последние октеты пула из ip.pool: диапазоны и отдельные адреса.

    Формат: ``231-236``, ``245-247,224``, ``231-236,224,226``. Явный
    ``/etc/samohosting_installer/ip.pool`` (или ``SELFHOST_IP_POOL``) может
    задавать любые допустимые адреса хоста 2..254 — это нужно, если штатный
    диапазон .200–.250 в сети уже занят. Если файла нет — исторический
    диапазон base..base+50 (не выше .250).
    """
    start = max(200, base)
    end = max(start, min(250, base + 50))
    try:
        raw = Path(IP_POOL_FILE).read_text().strip()
    except OSError:
        raw = os.environ.get("SELFHOST_IP_POOL", "").strip()
    out: list[int] = []
    for token in re.split(r"[,;\s]+", raw):
        if not token:
            continue
        match = re.fullmatch(r"(\d{1,3})\s*-\s*(\d{1,3})", token)
        if match:
            a = max(2, min(254, int(match.group(1))))
            b = max(a, min(254, int(match.group(2))))
            for value in range(a, b + 1):
                if value not in out:
                    out.append(value)
        elif token.isdigit():
            value = int(token)
            if 2 <= value <= 254 and value not in out:
                out.append(value)
    return out or list(range(start, end + 1))


def ip_pool_bounds(base: int) -> tuple[int, int]:
    candidates = ip_pool_candidates(base)
    return candidates[0], candidates[-1]


def net_debug(ctid: int, text: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "network.log").open("a", encoding="utf-8") as log:
            log.write(f"{now()} CT{ctid} {text}\n")
    except OSError:
        pass


def arp_mac(ip: str) -> str | None:
    out = subprocess.run(["ip", "neigh", "show", ip],
                         capture_output=True, text=True).stdout
    match = re.search(r"lladdr ([0-9a-f:]+)", out)
    return match.group(1).lower() if match else None


def ip_is_free(ip: str) -> bool:
    # ping ловит активные устройства, ARP — тех, кто не отвечает (телефоны, ТВ).
    result = subprocess.run(["ping", "-c", "1", "-W", "1", ip],
                            capture_output=True)
    return result.returncode != 0 and arp_mac(ip) is None


def enforce_static_address(ctid: int, ip: str, prefix: int,
                           gateway: str) -> bool:
    """Оставляет на eth0 только нужный адрес и шлюз (гасит DHCP)."""
    wanted = f"{ip}/{prefix}"
    pct_exec(ctid, "pkill", "-x", "dhclient", timeout=10)
    addrs = pct_exec(
        ctid, "sh", "-c",
        "ip -4 -o addr show eth0 | awk '{print $4}'", timeout=10,
    ).split()
    for addr in addrs:
        if addr != wanted:
            pct_exec(ctid, "ip", "addr", "del", addr, "dev", "eth0", timeout=10)
    pct_exec(ctid, "ip", "addr", "replace", wanted, "dev", "eth0", timeout=10)
    pct_exec(ctid, "ip", "route", "replace", "default", "via", gateway,
             timeout=10)
    for _ in range(20):
        seen = pct_exec(
            ctid, "sh", "-c",
            "ip -4 -o addr show eth0 | awk '{print $4}'", timeout=8,
        ).strip()
        if seen == wanted:
            return True
        time.sleep(1)
    return False


def assign_static_ip(ctid: int, containers: dict) -> tuple[bool, str]:
    """Переводит контейнер с DHCP на статический адрес из пула .200–.250."""
    config = subprocess.run(["pct", "config", str(ctid)],
                            capture_output=True, text=True).stdout
    net = re.search(r"^net0: (.*)$", config, re.M)
    if not net:
        return False, "нет net0"
    net0 = net.group(1)
    static = re.search(r"ip=(\d+\.\d+\.\d+\.\d+)/(\d+)", net0)
    if static:
        # Уже статический — проверяем, что адрес всё ещё наш (по MAC), иначе
        # подберём другой: роутер мог отдать его другому устройству.
        own_mac = re.search(r"hwaddr=([0-9A-Fa-f:]+)", net0)
        mac = own_mac.group(1).lower() if own_mac else None
        seen = arp_mac(static.group(1))
        if seen is None or seen == mac:
            params = network_params(ctid)
            if params and params["gateway"] and enforce_static_address(
                    ctid, static.group(1), params["prefix"], params["gateway"]):
                return True, static.group(1)

    params = network_params(ctid)
    if not params or not params["gateway"]:
        return False, "не удалось определить шлюз/подсеть"

    used = {(info or {}).get("ip") for info in containers.values()}
    base = pool_base_last()
    candidates = ip_pool_candidates(base)
    preferred = ctid if ctid in candidates else candidates[0]
    order = [preferred] + [x for x in candidates if x != preferred]
    for last in order:
        if not 1 <= last <= 254 or last == params["host_last"]:
            continue
        ip = f"{params['network']}.{last}"
        if ip == params.get("gateway"):
            continue
        if ip in used or not ip_is_free(ip):
            continue

        pct_exec(ctid, "cp", "/etc/network/interfaces",
                 "/etc/network/interfaces.selfhost-dhcp.bak", timeout=10)
        interfaces = (
            "auto lo\n"
            "iface lo inet loopback\n\n"
            "auto eth0\n"
            "iface eth0 inet static\n"
            f"    address {ip}/{params['prefix']}\n"
            f"    gateway {params['gateway']}\n"
        )
        write = subprocess.run(
            ["pct", "exec", str(ctid), "--", "sh", "-c",
             "cat > /etc/network/interfaces"],
            input=interfaces, text=True, capture_output=True,
        )
        net_debug(ctid, f"выбран {ip}, write_rc={write.returncode}")

        new_net0 = re.sub(r"ip=[^,]*", f"ip={ip}/{params['prefix']}", net0)
        if "gw=" in new_net0:
            new_net0 = re.sub(r"gw=[^,]*", f"gw={params['gateway']}", new_net0)
        else:
            new_net0 += f",gw={params['gateway']}"
        apply = subprocess.run(
            ["pct", "set", str(ctid), "-net0", new_net0],
            capture_output=True, text=True,
        )
        if apply.returncode != 0:
            net_debug(ctid, f"net0 rc={apply.returncode}: "
                            f"{(apply.stderr or apply.stdout).strip()[-120:]}")
            return False, (apply.stderr or apply.stdout).strip()[-160:]

        # Переключаем «на живом»: pct set добавляет статический адрес,
        # затем гасим DHCP-клиент и убираем старый адрес. Перезагрузка не нужна
        # (pct stop/reboot в LXC не гарантируют перезапуск сети).
        if enforce_static_address(ctid, ip, params["prefix"],
                                  params["gateway"]):
            pct_exec(ctid, "rm", "-f",
                     "/etc/network/interfaces.selfhost-dhcp.bak", timeout=10)
            net_debug(ctid, f"ok {ip} (живое переключение)")
            return True, ip
        seen = pct_exec(
            ctid, "sh", "-c",
            "ip -4 -o addr show eth0 | awk '{print $4}'", timeout=8,
        ).strip()
        net_debug(ctid, f"не применилось: хотим {ip}, видим {seen!r}")
        # Не получилось — возвращаем DHCP, чтобы не оставить без сети.
        pct_exec(ctid, "sh", "-c",
                 "[ -f /etc/network/interfaces.selfhost-dhcp.bak ] && "
                 "mv /etc/network/interfaces.selfhost-dhcp.bak "
                 "/etc/network/interfaces", timeout=10)
        revert = re.sub(r"ip=\d+\.\d+\.\d+\.\d+/\d+", "ip=dhcp", new_net0)
        revert = re.sub(r",gw=[^,]*", "", revert)
        subprocess.run(["pct", "set", str(ctid), "-net0", revert],
                       capture_output=True)
        subprocess.run(["timeout", "120", "pct", "stop", str(ctid)],
                       capture_output=True)
        subprocess.run(["pct", "start", str(ctid)], capture_output=True)
        return False, "статический адрес не применился"
    return False, "нет свободных адресов в пуле"


def log_network(app: str, ctid: int, ok: bool, info: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "network.log").open("a", encoding="utf-8") as log:
            status = "static" if ok else "dhcp"
            log.write(f"{now()} {app} CT{ctid} {status}: {info}\n")
    except OSError:
        pass


def log_engine_note(name: str, message: str) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / f"{name}.log").open("a", encoding="utf-8") as log:
            log.write(f"{now()} {message}\n")
    except OSError:
        pass


def configure_alpine_nextcloud(ctid: int, ip: str) -> tuple[bool, str]:
    """Прописывает финальный статический IP в trusted_domains Nextcloud."""
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ip or ""):
        return False, f"Nextcloud: некорректный IP {ip!r}"
    script = f"""set -e
su -s /bin/sh nextcloud -c "php /usr/share/webapps/nextcloud/occ config:system:set trusted_domains 1 --value={ip}"
su -s /bin/sh nextcloud -c "php /usr/share/webapps/nextcloud/occ config:system:set overwrite.cli.url --value=https://{ip}"
su -s /bin/sh nextcloud -c "php /usr/share/webapps/nextcloud/occ config:system:set overwritehost --value={ip}"
rc-service php-fpm85 restart >/dev/null 2>&1 || true
rc-service nginx restart >/dev/null 2>&1 || true
"""
    try:
        result = subprocess.run(
            ["pct", "exec", str(ctid), "--", "sh", "-s"],
            input=script, text=True, capture_output=True, timeout=120,
        )
    except Exception as exc:
        return False, f"Nextcloud: ошибка настройки trusted_domains: {exc}"
    if result.returncode != 0:
        return False, ("Nextcloud: не удалось прописать trusted_domains: "
                       + clean_error((result.stderr or result.stdout)[-300:]))
    code = "000"
    for _ in range(15):
        probe = subprocess.run(
            ["curl", "-k", "-s", "-o", "/dev/null", "-w", "%{http_code}",
             "--max-time", "5", f"https://{ip}/"],
            capture_output=True, text=True,
        )
        code = probe.stdout.strip() or "000"
        if code not in ("", "000"):
            break
        time.sleep(1)
    if code in ("", "000"):
        return True, f"Nextcloud настроен на https://{ip} (HTTP пока не ответил)"
    return True, f"Nextcloud настроен на https://{ip} (HTTP {code})"


ONLYOFFICE_ENV_PATH = "/etc/nextExplorer/.env"
ONLYOFFICE_ENV_KEYS = (
    "PUBLIC_URL",
    "ONLYOFFICE_URL",
    "ONLYOFFICE_SECRET",
    "ONLYOFFICE_LANG",
    "ONLYOFFICE_FORCE_SAVE",
)


def onlyoffice_url(info: dict | None) -> str:
    """URL Document Server для nextExplorer и дашборда (порт 8083)."""
    info = info or {}
    port = APP_PORTS["onlyoffice"]
    url = str(info.get("url") or "").strip().rstrip("/")
    if url:
        if re.match(r"^https?://[^/:]+:\d+$", url):
            return url
        if re.match(r"^https?://[^/]+$", url):
            return f"{url}:{port}"
        if url.startswith(("http://", "https://")):
            return url
    ip = str(info.get("ip") or "").strip()
    if ip:
        return f"http://{ip}:{port}"
    return ""


def read_onlyoffice_secret(ctid: int) -> str:
    """JWT-секрет из local.json Document Server (fallback: /root/onlyoffice.creds)."""
    raw = pct_exec(
        ctid, "cat", "/etc/onlyoffice/documentserver/local.json", timeout=15)
    if raw:
        try:
            data = json.loads(raw)
            services = data.get("services") or {}
            coauthoring = services.get("CoAuthoring") or {}
            secrets = coauthoring.get("secret") or {}
            for part in ("session", "browser", "inbox", "outbox"):
                value = (secrets.get(part) or {}).get("string")
                if value:
                    return str(value).strip()
        except Exception:
            pass
    raw = pct_exec(ctid, "cat", "/root/onlyoffice.creds", timeout=15)
    for line in (raw or "").splitlines():
        if line.strip().lower().startswith("secret:"):
            return line.split(":", 1)[1].strip()
    return ""


def update_env_text(text: str, values: dict[str, str]) -> str:
    """Актуализирует KEY=VALUE в .env, сохраняя остальные строки и порядок.

    Заменяет и закомментированные строки-шаблоны upstream (``# KEY=...``).
    """
    out: list[str] = []
    written: set[str] = set()
    for line in text.splitlines():
        match = re.match(r"^\s*#?\s*([A-Z][A-Z0-9_]*)\s*=", line)
        key = match.group(1) if match else None
        if key in values:
            if key not in written:
                out.append(f"{key}={values[key]}")
                written.add(key)
            continue
        out.append(line)
    missing = [key for key in values if key not in written]
    if missing:
        if out and out[-1].strip():
            out.append("")
        for key in missing:
            out.append(f"{key}={values[key]}")
    return "\n".join(out).rstrip() + "\n"


def restart_unit_fresh(ctid: int, unit: str,
                       timeout: int = 30) -> tuple[bool, str]:
    """Перезапускает unit, не зависая на graceful shutdown с открытыми SSE.

    nextExplorer при активных вкладках браузера может долго не завершаться по
    SIGTERM (systemd ждёт до 90 с). Для применения нового .env достаточно
    принудительно завершить процесс: Restart=always поднимет его заново.
    """
    def show() -> dict:
        res = subprocess.run(
            ["pct", "exec", str(ctid), "--", "systemctl", "show", unit,
             "-p", "ActiveState", "-p", "MainPID", "--no-pager"],
            capture_output=True, text=True, timeout=10,
        )
        data = {}
        for line in (res.stdout or "").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                data[key.strip()] = value.strip()
        return data

    before = show()
    old_pid = before.get("MainPID", "0")
    if before.get("ActiveState") != "inactive":
        subprocess.run(
            ["pct", "exec", str(ctid), "--", "systemctl", "kill",
             "--signal=SIGKILL", unit],
            capture_output=True, text=True, timeout=15,
        )
    deadline = time.time() + timeout
    start_sent = False
    while time.time() < deadline:
        current = show()
        state = current.get("ActiveState", "")
        pid = current.get("MainPID", "0")
        if state == "active" and pid not in ("", "0") and pid != old_pid:
            return True, ""
        if state in ("inactive", "failed") and not start_sent:
            subprocess.run(
                ["pct", "exec", str(ctid), "--", "systemctl", "start", unit],
                capture_output=True, text=True, timeout=15,
            )
            start_sent = True
        time.sleep(1)
    current = show()
    return False, (f"{unit}: не перезапустился за {timeout} с "
                   f"(ActiveState={current.get('ActiveState')}, "
                   f"MainPID={current.get('MainPID')})")


def configure_onlyoffice_integration(containers: dict) -> tuple[bool, str]:
    """Прописывает ONLYOFFICE_* и PUBLIC_URL в nextExplorer и перезапускает его."""
    ne = containers.get("nextexplorer") or {}
    oo = containers.get("onlyoffice") or {}
    ne_ctid = ne.get("ctid")
    oo_ctid = oo.get("ctid")
    if not (ne_ctid and oo_ctid):
        return False, ""
    try:
        ne_ctid, oo_ctid = int(ne_ctid), int(oo_ctid)
    except (TypeError, ValueError):
        return False, ""
    if (pct_status(ne_ctid) != "running"
            or pct_status(oo_ctid) != "running"):
        return False, ""
    secret = read_onlyoffice_secret(oo_ctid)
    if not secret:
        return False, "OnlyOffice: не удалось прочитать JWT-секрет"
    oo_url = onlyoffice_url(oo)
    if not oo_url:
        return False, "OnlyOffice: не удалось определить URL"
    ne_url = str(ne.get("url") or "").strip().rstrip("/")
    if not ne_url:
        ne_ip = ne.get("ip") or container_ip(ne_ctid)
        if ne_ip:
            ne_url = f"http://{ne_ip}:{APP_PORTS['nextexplorer']}"
    if ne_url and not re.match(r"^https?://", ne_url):
        ne_url = "http://" + ne_url
    if not ne_url:
        return False, "nextExplorer: не удалось определить публичный URL"
    current = subprocess.run(
        ["pct", "exec", str(ne_ctid), "--", "cat", ONLYOFFICE_ENV_PATH],
        capture_output=True, text=True, timeout=15,
    )
    if current.returncode != 0 or not current.stdout:
        return False, f"nextExplorer: не найден {ONLYOFFICE_ENV_PATH}"
    values = {
        "PUBLIC_URL": ne_url,
        "ONLYOFFICE_URL": oo_url,
        "ONLYOFFICE_SECRET": secret,
        "ONLYOFFICE_LANG": "ru",
        "ONLYOFFICE_FORCE_SAVE": "true",
    }
    updated = update_env_text(current.stdout, values)
    if updated == current.stdout:
        return True, f"интеграция OnlyOffice уже настроена ({oo_url})"
    ok, msg = write_ct_file(ne_ctid, ONLYOFFICE_ENV_PATH, updated,
                            mode=0o600)
    if not ok:
        return False, ("OnlyOffice: не удалось записать .env nextExplorer: "
                       + msg)
    pct_exec(ne_ctid, "chown", "explorer:explorer", ONLYOFFICE_ENV_PATH,
             timeout=10)
    restarted, restart_msg = restart_unit_fresh(ne_ctid, "nextexplorer")
    if not restarted:
        return False, ("OnlyOffice: .env записан, но nextExplorer не "
                       "перезапустился: " + restart_msg)
    return True, (f"интеграция OnlyOffice настроена: {oo_url} → "
                  f"nextExplorer ({ne_url})")


def resolve_entry(app: str, ctid: int) -> dict:
    ip = container_ip(ctid) if pct_status(ctid) else None
    if app == "samba":
        # Отдельный Docker-LXC с Dockge и единственным стеком samba.
        return {
            "ctid": ctid,
            "ip": ip,
            "url": f"http://{ip}:5001/compose/samba" if ip else None,
            "smb": f"smb://{ip}/smb_share" if ip else None,
        }
    port = APP_PORTS.get(app)
    scheme = APP_SCHEMES.get(app, "http")
    if ip and port:
        if scheme == "https" and port == 443:
            url = f"https://{ip}"
        else:
            url = f"{scheme}://{ip}:{port}"
    elif ip:
        url = f"{scheme}://{ip}"
    else:
        url = None
    return {"ctid": ctid, "ip": ip, "url": url}


def resolve_vm_entry(app: str, vmid: int) -> dict:
    status = qm_status(vmid)
    ip = vm_ip(vmid) if status == "running" else None
    port = APP_PORTS.get(app)
    scheme = APP_SCHEMES.get(app, "http")
    url = f"{scheme}://{ip}:{port}" if ip and port else None
    return {"vmid": vmid, "ip": ip, "url": url, "type": "vm"}


def next_ctid(used: set[int]) -> int:
    for ctid in range(CTID_START, CTID_END + 1):
        if ctid in used or pct_status(ctid) is not None or qm_status(ctid) is not None:
            continue
        return ctid
    raise RuntimeError("свободных VMID/CTID в пуле .200–.250 нет")


def ensure_diagnostics_off() -> None:
    """Не даём свежему core спрашивать про отправку диагностики.

    В community-scripts/core при отсутствии /usr/local/community-scripts/diagnostics
    вызывается whiptail с вопросом Send Diagnostics? — в автоустановке это
    зависание. Создаём файл с DIAGNOSTICS=no; если файл уже есть, не трогаем.
    """
    try:
        if not DIAGNOSTICS_FILE.exists():
            DIAGNOSTICS_FILE.parent.mkdir(parents=True, exist_ok=True)
            DIAGNOSTICS_FILE.write_text(
                "DIAGNOSTICS=no\n# Disabled by samohosting installer\n",
                encoding="utf-8",
            )
    except OSError:
        pass


def ensure_noninteractive_tools() -> None:
    """Ставит заглушку whiptail, чтобы helper-скрипты не ждали ввода в TUI.

    community-scripts/core вызывает whiptail даже в mode=default (например,
    предупреждение о свободном месте lvmthin). Возвращаем PATH с нашей
    заглушкой в начало для всех helper-процессов.
    """
    try:
        HELPER_BIN_DIR.mkdir(parents=True, exist_ok=True)
        stub = HELPER_BIN_DIR / "whiptail"
        if not stub.exists() or stub.read_text() != WHIPTAIL_STUB:
            stub.write_text(WHIPTAIL_STUB, encoding="utf-8")
            stub.chmod(0o755)
        CURL_HOME_DIR.mkdir(parents=True, exist_ok=True)
        curl_rc = CURL_HOME_DIR / ".curlrc"
        if not curl_rc.exists() or curl_rc.read_text() != CURL_RC:
            curl_rc.write_text(CURL_RC, encoding="utf-8")
            curl_rc.chmod(0o644)
    except OSError:
        pass


def helper_env() -> dict:
    # Повторы при обрывах TLS/сети: прямой GitHub периодически даёт curl (35).
    env = os.environ.copy()
    path = env.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
    env["PATH"] = f"{HELPER_BIN_DIR}:{path}"
    env["CURL_HOME"] = str(CURL_HOME_DIR)
    env["CURL_HOME"] = str(CURL_HOME_DIR)
    # Штатный ответ community-scripts/core на запрос запуска внешнего
    # установщика (Pi-hole, npm и т.п.): иначе helper ждёт ввод в stdin.
    env["var_external_installer"] = "yes"
    return env


def upstream_ref() -> str:
    catalog = load_json(CATALOG_FILE, {})
    return (catalog.get("upstream") or {}).get("commit") or "main"


def app_resources(catalog: dict, app_id: str) -> dict:
    for app in catalog.get("apps", []):
        if app.get("id") == app_id:
            res = app.get("resources") or {}
            return {
                "cores": int(res.get("cores") or 2),
                "ram": int(res.get("ram_mb") or 1024),
                "disk": int(res.get("disk_gb") or 8),
                "type": app.get("type") or "ct",
                "os": str(app.get("os") or "debian"),
                "os_version": str(app.get("os_version") or "13"),
                "privileged": bool(app.get("privileged")),
            }
    return {"cores": 2, "ram": 1024, "disk": 8, "type": "ct",
            "os": "debian", "os_version": "13", "privileged": False}


def unprivileged_value(res: dict) -> str:
    """var_unprivileged для upstream: 0 — privileged, 1 — обычный LXC."""
    return "0" if res.get("privileged") else "1"


def app_precheck(app_id: str) -> str | None:
    """Проверить обязательные параметры до создания CT/VM.

    Скрипты, которым нужны внешние учётные данные или домен, не должны
    тратить время на создание контейнера и падать непонятной ошибкой
    upstream-обёртки. Возвращаем понятное сообщение со списком переменных.
    """
    required = {
        "forgejo-runner": (
            (("var_forgejo_instance",), "URL Forgejo (var_forgejo_instance)"),
            (("var_forgejo_runner_uuid",), "UUID раннера (var_forgejo_runner_uuid)"),
            (("var_forgejo_runner_token",), "токен регистрации (var_forgejo_runner_token)"),
        ),
        "newt": (
            (("NEWT_ID", "var_newt_id"), "Pangolin Site ID (var_newt_id)"),
            (("NEWT_SECRET", "var_newt_secret"), "Pangolin Site Secret (var_newt_secret)"),
            (("PANGOLIN_ENDPOINT", "var_newt_endpoint"), "Pangolin endpoint (var_newt_endpoint)"),
        ),
        "netbird-server": (
            (("VM_NETBIRD_DOMAIN",), "публичный домен (VM_NETBIRD_DOMAIN)"),
        ),
    }.get(app_id)
    if not required:
        return None
    missing = [
        label for names, label in required
        if not any(os.environ.get(name, "").strip() for name in names)
    ]
    if missing:
        return "нужна настройка: " + ", ".join(missing)
    return None


def host_timezone() -> str:
    for path in ("/etc/timezone",):
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
            if value:
                return value
        except OSError:
            pass
    return os.environ.get("TZ", "").strip() or "Europe/Moscow"


def app_extra_env(app_id: str) -> dict:
    """Неинтерактивные ответы upstream-скриптам.

    Значения по умолчанию не перетирают уже заданные переменные окружения:
    helper_env() копирует os.environ, поэтому пользователь может переопределить
    версию, домен или другие параметры через var_* снаружи.
    """
    defaults: dict[str, str] = {}
    if app_id == "npmplus":
        defaults = {
            "var_npmplus_tz": host_timezone(),
            "var_npmplus_acme_email": "admin@local.com",
        }
    elif app_id == "linkwarden":
        defaults = {"var_linkwarden_adminer": "no"}
    elif app_id == "apache-tomcat":
        defaults = {
            "var_apache_tomcat_version": "11",
            "var_apache_tomcat_jdk_version": "21",
        }
    elif app_id == "postgresql":
        defaults = {
            "var_postgresql_version": "17",
            "var_postgresql_adminer": "no",
        }
    elif app_id == "silverbullet":
        # Не ставим Chromium (~700 MB) без явного запроса пользователя.
        defaults = {"var_silverbullet_runtime_api": "no"}
    elif app_id == "paperless-gpt":
        # Без явно заданных URL/токена ставим с placeholder-значениями:
        # пользователь заполнит их позже в .env, контейнер не падает.
        defaults = {
            "var_paperless_gpt_enter_url":
                "yes" if os.environ.get("var_paperless_gpt_url") else "no",
            "var_paperless_gpt_enter_token":
                "yes" if os.environ.get("var_paperless_gpt_api_token") else "no",
        }
    elif app_id == "opencloud":
        # Скрипт требует три FQDN с валидным TLD. Домашний домен по умолчанию
        # можно переопределить через var_opencloud_*_fqdn.
        defaults = {
            "var_opencloud_opencloud_fqdn": "opencloud.home.arpa",
            "var_opencloud_collabora_fqdn": "collabora.home.arpa",
            "var_opencloud_wopi_fqdn": "wopi.home.arpa",
        }
    elif app_id == "newt":
        defaults = {"var_newt_agent": "newt"}
    return {key: value for key, value in defaults.items()
            if key not in os.environ}


# Для этих приложений при неожиданном интерактивном вопросе лучше принять
# значение по умолчанию (пустая строка), чем подставить "y".
BLANK_STDIN_APPS = {
    "apache-tomcat", "postgresql", "silverbullet", "paperless-gpt",
    "opencloud", "newt", "forgejo-runner",
}


def app_stdin(app_id: str) -> str:
    """Ответы на случайные интерактивные вопросы helper-скрипта."""
    if app_id in BLANK_STDIN_APPS:
        return "\n\n\n\n"
    return "y\ny\ny\n"


class ProbeError(RuntimeError):
    """Сеть/прокси не дали проверить наличие скрипта (не путать с 404)."""


def http_status(url: str) -> int:
    last = "нет ответа"
    for _ in range(3):
        env = os.environ.copy()
        proxy_env(env)
        try:
            probe = subprocess.run(
                ["curl", "-sS", "-L", "-o", "/dev/null", "-w", "%{http_code}",
                 "--connect-timeout", "5", "--max-time", "12", url],
                capture_output=True, text=True, env=env, timeout=20,
            )
        except subprocess.TimeoutExpired:
            last = "таймаут curl"
            time.sleep(2)
            continue
        code = (probe.stdout or "").strip()
        if code.isdigit() and code != "000":
            return int(code)
        lines = [x.strip() for x in (probe.stderr or "").splitlines() if x.strip()]
        last = lines[-1][:140] if lines else "нет ответа"
        time.sleep(2)
    raise ProbeError(last)


def http_probe(url: str) -> bool:
    status = http_status(url)
    return 200 <= status < 400


def is_addon(app: str, ref: str) -> bool:
    url = f"{RAW_BASE}/{ref}/tools/addon/{app}.sh"
    return http_probe(url)


def inject_proxy_into_container(ctid: int, proxy: str, stop: threading.Event) -> None:
    """Прокидывает прокси внутрь LXC, как только контейнер появился.

    Community-скрипты запускают uv через `sudo --preserve-env=...` без наших
    переменных, поэтому прокси нужен в sudoers и /etc/environment.
    """
    if not proxy:
        return
    while not stop.is_set():
        if pct_status(ctid) is not None:
            script = (
                'printf "%s\\n" '
                '\'Defaults env_keep += "http_proxy https_proxy HTTP_PROXY HTTPS_PROXY '
                'no_proxy NO_PROXY all_proxy ALL_PROXY"\' '
                '> /etc/sudoers.d/90-selfhost-proxy; '
                'chmod 440 /etc/sudoers.d/90-selfhost-proxy; '
                f'cat > /etc/profile.d/90-selfhost-proxy.sh <<\'EOF\'\n'
                "export http_proxy='" + proxy + "'\n"
                "export https_proxy='" + proxy + "'\n"
                "export HTTP_PROXY='" + proxy + "'\n"
                "export HTTPS_PROXY='" + proxy + "'\n"
                f"export no_proxy='{NO_PROXY_HOSTS}'\n"
                f"export NO_PROXY='{NO_PROXY_HOSTS}'\n"
                "EOF\n"
                "chmod 644 /etc/profile.d/90-selfhost-proxy.sh"
            )

            pct_exec(ctid, "sh", "-c", script, timeout=20)
            check = subprocess.run(
                ["pct", "exec", str(ctid), "--", "test", "-s",
                 "/etc/sudoers.d/90-selfhost-proxy"],
                capture_output=True,
            )
            if check.returncode == 0:
                configure_docker_proxy(ctid, restart=False)
                return
        stop.wait(5)


def docker_restart_wait(ctid: int) -> None:
    """Перезапускает docker в контейнере (если активен) и ждёт готовности."""
    try:
        subprocess.run(
            ["pct", "exec", str(ctid), "--", "sh", "-c",
             "systemctl is-active -q docker || exit 0; "
             "systemctl restart docker >/dev/null 2>&1 || true"],
            capture_output=True, timeout=90,
        )
        for _ in range(30):
            probe = subprocess.run(
                ["pct", "exec", str(ctid), "--", "docker", "info"],
                capture_output=True, timeout=15,
            )
            if probe.returncode == 0:
                return
            time.sleep(1)
    except Exception:
        pass


def configure_docker_proxy(ctid: int, restart: bool = True) -> None:
    """Прописывает HTTP-прокси в Docker daemon контейнера (если Docker есть).

    Docker daemon не наследует http_proxy из окружения, поэтому compose pull
    внутри LXC без этой настройки ходит напрямую в Docker Hub. Аккуратно
    сливаем с существующим daemon.json (log-driver и т.п.).
    """
    proxy = PROXY_ENV_URL or start_proxy_bridge()
    if not proxy:
        return
    try:
        existing = subprocess.run(
            ["pct", "exec", str(ctid), "--", "cat", "/etc/docker/daemon.json"],
            capture_output=True, text=True, timeout=15,
        ).stdout
        try:
            data = json.loads(existing) if existing.strip().startswith("{") else {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        before = dict(data)
        data.setdefault("log-driver", "journald")
        data["proxies"] = {
            "http-proxy": proxy,
            "https-proxy": proxy,
            "no-proxy": NO_PROXY_HOSTS,
        }
        if data == before:
            return
        content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        subprocess.run(
            ["pct", "exec", str(ctid), "--", "sh", "-c",
             "mkdir -p /etc/docker && cat > /etc/docker/daemon.json"],
            input=content, text=True, capture_output=True, timeout=15,
        )
        if restart:
            docker_restart_wait(ctid)
    except Exception:
        pass


def cleanup_proxy_in_container(ctid: int) -> None:
    """Убирает прокси из LXC после установки: мост живёт только в движке.

    Кроме наших файлов чистим и те, что пишет бэкенд community-скриптов,
    увидев HTTP_PROXY: profile.d, apt.conf и /etc/environment. В Docker
    daemon.json убираем proxies, чтобы контейнеры не ходили в мёртвый мост.
    """
    pct_exec(ctid, "sh", "-c",
             "rm -f /etc/sudoers.d/90-selfhost-proxy "
             "/etc/profile.d/90-selfhost-proxy.sh "
             "/etc/profile.d/90-http-proxy.sh "
             "/etc/apt/apt.conf.d/95http-proxy "
             "/etc/apt/apt.conf.d/99-selfhost-proxy; "
             "if [ -f /etc/environment ]; then "
             "sed -i -E '/^[[:space:]]*(http|https|ftp|all|no)_proxy=/Id' "
             "/etc/environment; fi", timeout=20)
    # Убираем proxies из daemon.json (аккуратно через python3 в контейнере
    # или на хосте, если python3 нет).
    try:
        raw = subprocess.run(
            ["pct", "exec", str(ctid), "--", "cat", "/etc/docker/daemon.json"],
            capture_output=True, text=True, timeout=15,
        ).stdout
        if raw.strip().startswith("{"):
            data = json.loads(raw)
            if isinstance(data, dict) and "proxies" in data:
                data.pop("proxies", None)
                content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
                subprocess.run(
                    ["pct", "exec", str(ctid), "--", "sh", "-c",
                     "cat > /etc/docker/daemon.json"],
                    input=content, text=True, capture_output=True, timeout=15,
                )
                docker_restart_wait(ctid)
    except Exception:
        pass


def run_base_container_once(app: str, ctid: int, res: dict, ref: str,
                            log_path: Path,
                            net_alloc: dict | None = None) -> tuple[bool, str]:
    script = f"{RAW_BASE}/{ref}/ct/docker.sh"
    env = helper_env()
    env.update({
        "var_ctid": str(ctid),
        "var_hostname": f"{app}-addon",
        "var_os": "debian",
        "var_version": "13",
        "var_cpu": str(res["cores"]),
        "var_ram": str(res["ram"]),
        "var_disk": str(res["disk"]),
        "var_unprivileged": unprivileged_value(res),
        "var_container_storage": "local-lvm",
        "var_template_storage": "local",
        "var_docker_socket": "n",
        "var_verbose": "yes",
        "mode": "default",
        "COMMUNITY_SCRIPTS_URL": f"{RAW_BASE}/{ref}",
        "COMMUNITY_SCRIPTS_CORE_URL": CORE_URL,
        "TERM": "xterm",
    })
    add_net_env(env, net_alloc)
    proxy_env(env)
    stop = threading.Event()
    proxy = PROXY_ENV_URL or start_proxy_bridge()
    injector = None
    if proxy:
        injector = threading.Thread(
            target=inject_proxy_into_container, args=(ctid, proxy, stop),
            daemon=True)
        injector.start()
    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"# {now()} {app} базовый LXC ctid={ctid}\n# {script}\n")
            log.flush()
            try:
                # input= обязателен: helper не должен читать stdin с /dev/tty1
                # TUI (иначе upstream stty sane сбрасывает cbreak curses).
                result = run_cancelable(
                    ["timeout", "-k", "10", str(INSTALL_TIMEOUT),
                     "bash", "-c",
                     f'rm -f /tmp/selfhost-base-{app}.sh; '
                     f'curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 '
                     f'--connect-timeout 10 --max-time 120 '
                     f'{script} -o /tmp/selfhost-base-{app}.sh && '
                     f'bash /tmp/selfhost-base-{app}.sh default'],
                    input="y\ny\ny\n", text=True,
                    env=env, stdout=log, stderr=subprocess.STDOUT,
                    timeout=INSTALL_TIMEOUT + 30,
                )
            except subprocess.TimeoutExpired:
                log.write("\n# таймаут создания базового контейнера\n")
                return False, "таймаут создания базового контейнера"
            if result.returncode == 124:
                log.write("\n# таймаут создания базового контейнера\n")
                return False, "таймаут создания базового контейнера"
    finally:
        stop.set()
        if injector:
            injector.join(timeout=10)
    if result.returncode == 0 and pct_status(ctid) is not None:
        if CANCEL.is_set():
            raise InstallCancelled()
        # Docker внутри LXC требует nesting (и keyctl для части образов).
        subprocess.run(["pct", "set", str(ctid), "--features", "nesting=1,keyctl=1"],
                       capture_output=True)
        subprocess.run(["pct", "stop", str(ctid)], capture_output=True)
        subprocess.run(["pct", "start", str(ctid)], capture_output=True)
        for _ in range(30):
            if CANCEL.is_set():
                raise InstallCancelled()
            if container_ip(ctid):
                break
            time.sleep(2)
        # Прокси-настройки Docker (daemon.json) уже записаны injector'ом до
        # установки Docker; addon сам настроит/перезапустит Docker при
        # необходимости. Лишние restart'ы здесь дают systemd start-limit-hit.
        return True, f"базовый контейнер {ctid} создан"
    tail = log_path.read_text(errors="replace")[-4000:]
    return False, "ошибка базового LXC: " + clean_error(tail)


ADDON_TRANSIENT_MARKERS = (
    "curl: (35)", "curl: (28)", "curl: (6)", "curl: (7)", "curl: (56)",
    "tls connect error", "unexpected eof", "connection timed out",
    "temporary failure", "could not resolve", "failed to connect",
    "operation timed out", "ssl routines", "eof", "connection reset",
    "failed to authorize", "failed to fetch anonymous token",
    "auth.docker.io", "registry-1.docker.io", "tls handshake timeout",
    "i/o timeout", "git dns:", "github.com:(  ✖", "github.com:(✖",
    "interrupted by user (sigint)", "aborted by user (sigint)",
    "failed to download gpg key", "download.docker.com",
    "check network connectivity", "cannot initiate the connection",
    "network is unreachable", "unable to fetch some archives",
    "apt: package manager error",
)

def transient_failure(text: str) -> bool:
    """Сетевая/TLS-ошибка во время установки, которую имеет смысл повторить."""
    low = (text or "").lower()
    return any(marker in low for marker in ADDON_TRANSIENT_MARKERS)


def run_base_container(app: str, ctid: int, res: dict, ref: str,
                       log_path: Path,
                       net_alloc: dict | None = None) -> tuple[bool, str]:
    """Создаёт базовый LXC для addon/Samba с повтором сетевых сбоев."""
    for attempt in range(1, INSTALL_RETRY_ATTEMPTS + 1):
        ok, message = run_base_container_once(app, ctid, res, ref, log_path,
                                              net_alloc=net_alloc)
        if ok or attempt >= INSTALL_RETRY_ATTEMPTS or CANCEL.is_set():
            return ok, message
        try:
            tail = log_path.read_text(errors="replace")[-12000:]
        except OSError:
            tail = ""
        if not transient_failure(tail + "\n" + message):
            return False, message
        log_engine_note(
            app,
            f"сетевая ошибка базового контейнера (попытка {attempt}/"
            f"{INSTALL_RETRY_ATTEMPTS}), повтор через "
            f"{INSTALL_RETRY_DELAY} с: {message[:200]}")
        cleaned, clean_msg = cleanup_failed_ct(
            ctid, (net_alloc or {}).get("ip"))
        if not cleaned:
            return False, message + "; " + clean_msg
        time.sleep(INSTALL_RETRY_DELAY)
        if CANCEL.is_set():
            raise InstallCancelled()
    return False, message


# Маркеры частичной установки addon: если файл уже есть, при повторе
# отвечаем "нет" на Uninstall и "да" на Update вместо повторного Install.
ADDON_INSTALL_MARKERS = {
    "dockge": "/opt/dockge/compose.yaml",
    "runtipi": "/opt/runtipi",
    "dokploy": "/etc/dokploy",
    "komodo": "/opt/komodo",
}


def addon_stdin(app: str, ctid: int) -> str:
    marker = ADDON_INSTALL_MARKERS.get(app)
    if marker:
        exists = subprocess.run(
            ["pct", "exec", str(ctid), "--", "test", "-e", marker],
            capture_output=True, timeout=15,
        )
        if exists.returncode == 0:
            return "\ny\n"
    return "y\ny\n"


def run_addon(app: str, ctid: int, ref: str, log_path: Path,
              progress_cb=None) -> tuple[bool, str]:
    url = f"{RAW_BASE}/{ref}/tools/addon/{app}.sh"
    port = APP_PORTS.get(app)
    if progress_cb:
        progress_cb(55, "установка Docker и addon")
    env = helper_env()
    proxy_env(env)
    if PROXY_ENV_URL:
        configure_docker_proxy(ctid, restart=True)
    result = None
    attempts = 0
    with log_path.open("a", encoding="utf-8") as log:
        for attempt in range(1, 5):
            attempts = attempt
            offset = log_path.stat().st_size
            log.write(f"\n# {now()} addon {url} (попытка {attempt}/4)\n")
            log.flush()
            cmd = (
                "rm -f /tmp/addon.sh; "
                f"for i in 1 2 3; do curl -fsSL --retry 3 --retry-all-errors "
                f"--retry-delay 2 --connect-timeout 10 --max-time 90 "
                f"{url} -o /tmp/addon.sh && break; sleep 3; done; "
                "[ -s /tmp/addon.sh ] || exit 75; bash /tmp/addon.sh"
            )
            try:
                result = run_cancelable(
                    ["timeout", "-k", "10", str(INSTALL_TIMEOUT),
                     "pct", "exec", str(ctid), "--", "bash", "-c", cmd],
                    input=addon_stdin(app, ctid), text=True, stdout=log,
                    stderr=subprocess.STDOUT, timeout=INSTALL_TIMEOUT + 30,
                    env=env,
                )
            except subprocess.TimeoutExpired:
                log.write("\n# таймаут установки addon\n")
                log.flush()
                return False, "таймаут установки addon"
            if result.returncode == 124:
                log.write("\n# таймаут установки addon\n")
                log.flush()
                return False, "таймаут установки addon"
            log.flush()
            if result.returncode == 0:
                break
            segment = ""
            try:
                with log_path.open("r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(offset)
                    segment = fh.read()[-12000:].lower()
            except OSError:
                pass
            transient = any(marker in segment
                            for marker in ADDON_TRANSIENT_MARKERS)
            if attempt < 4 and transient:
                log.write(f"\n# сетевая ошибка addon (попытка {attempt}/4), "
                          "повтор через 8 с\n")
                log.flush()
                time.sleep(8)
                continue
            break

    if result is None:
        return False, "addon не запустился"
    if result.returncode != 0:
        # Иногда скрипт возвращает ошибку после того, как сервис уже поднялся.
        # Проверяем фактический порт, чтобы не записать ложный статус failed.
        probe_code = "000"
        ip = container_ip(ctid)
        if ip and port:
            for _ in range(8):
                if CANCEL.is_set():
                    raise InstallCancelled()
                probe = subprocess.run(
                    ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                     "--max-time", "3", f"http://{ip}:{port}/"],
                    capture_output=True, text=True,
                )
                probe_code = probe.stdout.strip() or "000"
                if probe_code not in ("", "000"):
                    break
                time.sleep(2)
        if probe_code not in ("", "000"):
            with log_path.open("a", encoding="utf-8") as log:
                log.write(f"\n# addon завершился с кодом {result.returncode}, "
                          f"но сервис отвечает HTTP {probe_code}; "
                          "считаем установленным\n")
        else:
            if env.get("HTTP_PROXY"):
                cleanup_proxy_in_container(ctid)
            tail = log_path.read_text(errors="replace")[-4000:]
            return False, f"ошибка addon (попыток: {attempts}): " + clean_error(tail)

    def wait_port(timeout_s: int = 60) -> str:
        ip = container_ip(ctid)
        if not (ip and port):
            return "000"
        code = "000"
        for _ in range(timeout_s // 2):
            if CANCEL.is_set():
                raise InstallCancelled()
            probe = subprocess.run(
                ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                 "--max-time", "5", f"http://{ip}:{port}/"],
                capture_output=True, text=True,
            )
            code = probe.stdout.strip() or "000"
            if code not in ("000", ""):
                break
            time.sleep(2)
        return code

    # Для addon без известного порта (например, новый upstream-скрипт)
    # не делаем ложный failed из-за отсутствия записи в APP_PORTS:
    # ориентируемся на код возврата скрипта и живой контейнер.
    if not port:
        if env.get("HTTP_PROXY"):
            cleanup_proxy_in_container(ctid)
        if pct_status(ctid) is None:
            return False, "addon установлен, но контейнер не найден"
        if progress_cb:
            progress_cb(97, "проверка сервиса")
        return True, f"addon установлен в контейнер {ctid} (порт не проверялся)"

    code = wait_port(60)
    # Убираем прокси из контейнера после установки addon; перезапуск docker
    # может уронить сервис — поэтому проверяем порт ещё раз с запасом:
    # Runtipi и другие compose-стеки поднимаются после рестарта не мгновенно.
    if env.get("HTTP_PROXY"):
        cleanup_proxy_in_container(ctid)
        code = wait_port(120)
    if code in ("", "000"):
        return False, f"addon установлен, но порт {port} не отвечает"
    if progress_cb:
        progress_cb(97, "проверка сервиса")
    return True, f"addon установлен в контейнер {ctid}"


ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def clean_error(text: str, limit: int = 160) -> str:
    text = ANSI_RE.sub("", text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        low = line.lower()
        if "[error]" in low or "error:" in low or "exit code" in low:
            return line[:limit]
    return (lines[-1] if lines else "неизвестная ошибка")[:limit]


def read_proxy() -> str:
    for path in ("/etc/samohosting_installer/proxy.url",):
        try:
            value = Path(path).read_text().strip()
            if value:
                return value
        except OSError:
            pass
    return os.environ.get("SELFHOST_PROXY", "").strip()


NO_PROXY_HOSTS = "localhost,127.0.0.1,.local,.debian.org,debian.org"


# --- HTTP→SOCKS5 мост --------------------------------------------------------
#
# Community-скрипты (и uv, и apt) уверенно понимают HTTP-прокси с CONNECT,
# но не SOCKS5. Поэтому локально поднимаем простой CONNECT-прокси без внешних
# зависимостей, который туннелирует соединения в SOCKS5-прокси пользователя.
# Слушает 0.0.0.0, чтобы шлюз был доступен из контейнеров.

PROXY_BRIDGE = None
PROXY_ENV_URL = ""


def _socks5_connect(socks_url: str, host: str, port: int, timeout: float = 20) -> socket.socket:
    import socket as _socket
    match = re.match(r"socks5h?://(?:([^:@/]+):([^@/]*)@)?([^:/]+):(\d+)", socks_url)
    if not match:
        raise OSError(f"не разобрать прокси: {socks_url}")
    user, password, s_host, s_port = match.groups()
    sock = _socket.create_connection((s_host, int(s_port)), timeout=timeout)
    try:
        methods = b"\x00\x02" if user else b"\x00"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        reply = _recv_exact(sock, 2)
        if reply[1] == 0x02:
            user_b = (user or "").encode()
            pass_b = (password or "").encode()
            sock.sendall(b"\x01" + bytes([len(user_b)]) + user_b + bytes([len(pass_b)]) + pass_b)
            auth = _recv_exact(sock, 2)
            if auth[1] != 0:
                raise OSError("SOCKS5: неверный логин/пароль")
        elif reply[1] != 0x00:
            raise OSError("SOCKS5: метод авторизации не поддержан")

        host_b = host.encode()
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b
                     + int(port).to_bytes(2, "big"))
        head = _recv_exact(sock, 4)
        if head[1] != 0x00:
            raise OSError(f"SOCKS5: код ошибки {head[1]}")
        atyp = head[3]
        if atyp == 0x01:
            _recv_exact(sock, 4 + 2)
        elif atyp == 0x03:
            length = _recv_exact(sock, 1)[0]
            _recv_exact(sock, length + 2)
        elif atyp == 0x04:
            _recv_exact(sock, 16 + 2)
        return sock
    except Exception:
        sock.close()
        raise


def _connect_with_retry(socks_url: str, host: str, port: int, attempts: int = 4):
    last = None
    for attempt in range(attempts):
        try:
            return _socks5_connect(socks_url, host, port)
        except Exception as exc:  # SOCKS-прокси иногда рвёт соединение на старте
            last = exc
            time.sleep(1 + attempt)
    raise last


def _recv_exact(sock, count: int) -> bytes:
    data = b""
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise OSError("SOCKS5: соединение закрыто")
        data += chunk
    return data


class ProxyBridge(threading.Thread):
    def __init__(self, socks_url: str):
        super().__init__(daemon=True)
        import socket as _socket
        self.socks_url = socks_url
        self.server = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        self.server.setsockopt(_socket.SOL_SOCKET, _socket.SO_REUSEADDR, 1)
        self.server.bind(("0.0.0.0", 0))
        self.server.listen(64)
        self.port = self.server.getsockname()[1]
        self._stopped = threading.Event()

    def run(self) -> None:
        import socket as _socket
        while not self._stopped.is_set():
            try:
                client, _ = self.server.accept()
            except OSError:
                break
            threading.Thread(target=self._serve_client, args=(client,), daemon=True).start()

    def _serve_client(self, client) -> None:
        upstream = None
        try:
            client.settimeout(20)
            data = b""
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = client.recv(4096)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            request_line = head.split(b"\r\n", 1)[0].decode(errors="replace")
            parts = request_line.split()
            if len(parts) < 2:
                client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                return
            method = parts[0].upper()
            target = parts[1]
            if method == "CONNECT":
                if target.startswith("["):
                    host, _, port = target[1:].partition("]:")
                else:
                    host, _, port = target.rpartition(":")
                if not host or not port.isdigit():
                    client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    return
                upstream = _connect_with_retry(self.socks_url, host, int(port))
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                if rest:
                    upstream.sendall(rest)
            else:
                # Обычный HTTP: apt/curl шлют абсолютный URI и ждут проксирования.
                match = re.match(r"https?://([^/:]+)(?::(\d+))?(/.*)?$", target)
                if not match:
                    client.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
                    return
                scheme = target.split("://", 1)[0].lower()
                host = match.group(1)
                port = int(match.group(2) or (443 if scheme == "https" else 80))
                path = match.group(3) or "/"
                header_lines = head.split(b"\r\n")[1:]
                kept = []
                for line in header_lines:
                    low = line.lower()
                    if low.startswith(b"proxy-connection:"):
                        continue
                    if low.startswith(b"connection:"):
                        continue
                    kept.append(line)
                kept.append(b"Connection: close")
                request = (f"{method} {path} {parts[2] if len(parts) > 2 else 'HTTP/1.1'}"
                           .encode() + b"\r\n" + b"\r\n".join(kept) + b"\r\n\r\n" + rest)
                upstream = _connect_with_retry(self.socks_url, host, port)
                upstream.sendall(request)
            client.settimeout(None)
            upstream.settimeout(None)
            self._relay(client, upstream)
        except Exception:
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            except OSError:
                pass
        finally:
            for sock in (client, upstream):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    @staticmethod
    def _relay(a, b) -> None:
        import select
        socks = [a, b]
        while True:
            readable, _, errored = select.select(socks, [], socks, 300)
            if errored or not readable:
                return
            for sock in readable:
                other = b if sock is a else a
                try:
                    chunk = sock.recv(65536)
                except OSError:
                    return
                if not chunk:
                    return
                try:
                    other.sendall(chunk)
                except OSError:
                    return

    def stop(self) -> None:
        self._stopped.set()
        try:
            self.server.close()
        except OSError:
            pass


def host_lan_ip() -> str:
    import socket as _socket
    try:
        probe = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        try:
            probe.close()
        except OSError:
            pass


def start_proxy_bridge() -> str:
    global PROXY_BRIDGE, PROXY_ENV_URL
    proxy = read_proxy()
    if not proxy:
        return ""
    if proxy.startswith("socks5") and PROXY_BRIDGE is None:
        PROXY_BRIDGE = ProxyBridge(proxy)
        PROXY_BRIDGE.start()
        PROXY_ENV_URL = f"http://{host_lan_ip()}:{PROXY_BRIDGE.port}"
        print(f"# прокси-мост: {proxy} → {PROXY_ENV_URL}", file=sys.stderr)
    elif PROXY_BRIDGE is None:
        PROXY_ENV_URL = proxy
    return PROXY_ENV_URL


def proxy_env(env: dict) -> None:
    proxy = PROXY_ENV_URL or start_proxy_bridge()
    if proxy:
        env["http_proxy"] = proxy
        env["https_proxy"] = proxy
        env["HTTP_PROXY"] = proxy
        env["HTTPS_PROXY"] = proxy
        env["NO_PROXY"] = NO_PROXY_HOSTS
        env["no_proxy"] = NO_PROXY_HOSTS


SAMBA_STACK_UP_SCRIPT = r"""#!/bin/bash
# Держит стек Samba запущенным: старт при загрузке CT, ретраи и восстановление
# после docker compose down / docker stop samba. Не блокирует старт CT.
set -u
STACK_DIR=/opt/stacks/samba
cd "$STACK_DIR" || exit 1
state=""
while :; do
  if docker inspect -f '{{.State.Running}}' samba 2>/dev/null | grep -qx true; then
    [ "$state" = up ] || echo "$(date -Is) стек Samba запущен"
    state=up
    sleep 15
    continue
  fi
  if timeout 180 docker compose up -d --quiet-pull >/dev/null 2>&1; then
    echo "$(date -Is) стек Samba поднят"
    state=up
    sleep 10
  else
    [ "$state" = down ] || echo "$(date -Is) стек Samba недоступен, повтор"
    state=down
    sleep 5
  fi
done
"""

SAMBA_STACK_UNIT = """[Unit]
Description=Proxmox Selfhosting Edition - SMB Share stack (Docker Compose)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/selfhost-samba-stack-up.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""

SMB_MOUNT_UP_SCRIPT = r"""#!/bin/bash
# Монтирует SMB-шару из Samba-CT в /mnt/smb_share на хосте и держит её живой.
# При недоступности Samba-CT контейнеры продолжают работать: точка остаётся
# пустым каталогом, а сервис повторяет попытку в фоне.
set -u
TARGET=/mnt/smb_share
SOURCE="__SOURCE__"
CREDS=/etc/samohosting_installer/smb-share.credentials
LOG=/var/log/selfhost-smb-mount.log
OPTS="credentials=$CREDS,vers=3.0,uid=0,gid=0,file_mode=0777,dir_mode=0777,soft,iocharset=utf8"
mkdir -p "$TARGET"
log() { echo "$(date -Is) $*" >>"$LOG"; }
state=""
while :; do
  fstype="$(findmnt -n -o FSTYPE --mountpoint "$TARGET" 2>/dev/null || true)"
  if [ "$fstype" = "cifs" ]; then
    if timeout 5 ls "$TARGET" >/dev/null 2>&1; then
      [ "$state" = up ] || log "смонтировано $SOURCE -> $TARGET"
      state=up
      sleep 15
      continue
    fi
    [ "$state" = down ] || log "CIFS-монт устарел, перемонтирую"
    umount -l "$TARGET" 2>/dev/null || true
  fi
  if [ -r "$CREDS" ]; then
    err="$(timeout 12 mount -t cifs "$SOURCE" "$TARGET" -o "$OPTS" 2>&1)"
    rc=$?
    if [ "$rc" -eq 0 ]; then
      log "смонтировано $SOURCE -> $TARGET"
      state=up
      sleep 15
      continue
    fi
    [ "$state" = down ] || log "Samba недоступна, повтор: $err"
  else
    [ "$state" = down ] || log "нет файла учётных данных $CREDS"
  fi
  state=down
  sleep 5
done
"""

SMB_MOUNT_UNIT_TMPL = """[Unit]
Description=Proxmox Selfhosting Edition - SMB Share mount (/mnt/smb_share)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/sbin/selfhost-smb-mount.sh
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def ensure_samba_volume(ctid: int) -> tuple[bool, str]:
    """Том данных SMB-шары внутри Samba-CT (local-lvm), не на корне PVE."""
    config = subprocess.run(
        ["pct", "config", str(ctid)], capture_output=True, text=True,
    ).stdout
    has_volume = False
    for row in config.splitlines():
        if not re.match(r"^mp\d+:", row):
            continue
        fields = row.split(":", 1)[1].strip().split(",")
        volume = fields[0].strip()
        options = dict(part.split("=", 1) for part in fields[1:] if "=" in part)
        if (volume.startswith("local-lvm:")
                and options.get("mp") == SHARE_CT_PATH):
            has_volume = True
            break
    if has_volume:
        if pct_status(ctid) is not None:
            mounted = pct_exec(
                ctid, "sh", "-c",
                f"grep -qs ' {SHARE_CT_PATH} ' /proc/mounts && echo mounted",
                timeout=10,
            ).strip()
            if mounted == "mounted":
                pct_exec(ctid, "chmod", "0777", SHARE_CT_PATH, timeout=10)
        return True, f"том {SHARE_CT_PATH} уже подключён"
    used = {int(match.group(1))
            for match in re.finditer(r"^mp(\d+):", config, re.M)}
    index = 0
    while index in used:
        index += 1
    result = subprocess.run(
        ["pct", "set", str(ctid), f"-mp{index}",
         f"local-lvm:{SHARE_VOLUME_GB},mp={SHARE_CT_PATH}"],
        capture_output=True, text=True, timeout=180,
    )
    if result.returncode != 0:
        return False, ("не удалось выделить том SMB на local-lvm: "
                       + clean_error((result.stderr or result.stdout)[-300:]))
    mounted = pct_exec(
        ctid, "sh", "-c",
        f"grep -qs ' {SHARE_CT_PATH} ' /proc/mounts && echo mounted",
        timeout=10,
    ).strip()
    if mounted != "mounted" and pct_status(ctid) is not None:
        subprocess.run(["pct", "stop", str(ctid)], capture_output=True,
                       timeout=120)
        subprocess.run(["pct", "start", str(ctid)], capture_output=True,
                       timeout=120)
        for _ in range(20):
            mounted = pct_exec(
                ctid, "sh", "-c",
                f"grep -qs ' {SHARE_CT_PATH} ' /proc/mounts && echo mounted",
                timeout=10,
            ).strip()
            if mounted == "mounted":
                break
            time.sleep(1)
    if mounted != "mounted":
        return False, f"том {SHARE_CT_PATH} создан, но не смонтирован в CT {ctid}"
    pct_exec(ctid, "chmod", "0777", SHARE_CT_PATH, timeout=10)
    return True, f"том {SHARE_CT_PATH} ({SHARE_VOLUME_GB}G, local-lvm) создан"


def ensure_samba_service(ctid: int) -> tuple[bool, str]:
    """Автозапуск/ретраи стека Samba внутри Samba-CT через systemd."""
    ok, message = write_ct_file(ctid, SAMBA_STACK_SCRIPT_CT,
                                SAMBA_STACK_UP_SCRIPT, 0o755)
    if not ok:
        return False, "скрипт сервиса Samba: " + message
    ok, message = write_ct_file(ctid, "/etc/systemd/system/selfhost-samba-stack.service",
                                SAMBA_STACK_UNIT, 0o644)
    if not ok:
        return False, "unit сервиса Samba: " + message
    pct_exec(ctid, "systemctl", "daemon-reload", timeout=30)
    pct_exec(ctid, "systemctl", "enable", "selfhost-samba-stack.service",
             timeout=30)
    pct_exec(ctid, "systemctl", "restart", "selfhost-samba-stack.service",
             timeout=30)
    return True, "сервис selfhost-samba-stack активен"


def ensure_host_smb_mount(samba_ip: str, password: str) -> tuple[bool, str]:
    """Настраивает CIFS-монт SMB-шары на хосте в /mnt/smb_share + retry-сервис."""
    if not re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", samba_ip or ""):
        return False, f"некорректный IP Samba-CT: {samba_ip!r}"
    if not (shutil.which("mount.cifs") or os.path.exists("/usr/sbin/mount.cifs")):
        try:
            subprocess.run(["apt-get", "update", "-qq"], capture_output=True,
                           timeout=300)
            subprocess.run(["apt-get", "install", "-y", "-qq", "cifs-utils"],
                           capture_output=True, timeout=300)
        except Exception:
            pass
        if not (shutil.which("mount.cifs") or os.path.exists("/usr/sbin/mount.cifs")):
            return False, "на хосте нет mount.cifs (cifs-utils)"
    try:
        write_host_file(SMB_HOST_CREDS,
                        f"username=samohosting\npassword={password}\n", 0o600)
        source = f"//{samba_ip}/smb_share"
        write_host_file(SMB_MOUNT_SCRIPT,
                        SMB_MOUNT_UP_SCRIPT.replace("__SOURCE__", source), 0o755)
        write_host_file(SMB_MOUNT_UNIT, SMB_MOUNT_UNIT_TMPL, 0o644)
        subprocess.run(["systemctl", "daemon-reload"], capture_output=True,
                       timeout=60)
        subprocess.run(["systemctl", "enable", "selfhost-smb-mount.service"],
                       capture_output=True, timeout=60)
        subprocess.run(["systemctl", "restart", "selfhost-smb-mount.service"],
                       capture_output=True, timeout=60)
    except Exception as exc:
        return False, f"настройка CIFS-монта хоста: {exc}"
    for _ in range(15):
        fstype = subprocess.run(
            ["findmnt", "-n", "-o", "FSTYPE", "--mountpoint", SHARE_HOST_PATH],
            capture_output=True, text=True,
        ).stdout.strip()
        if fstype == "cifs":
            return True, f"CIFS-монт {source} активен"
        time.sleep(1)
    return True, (f"сервис CIFS-монта запущен, {source} подключится в фоне")


def ensure_nextexplorer_local_folder(ctid: int) -> tuple[bool, str]:
    """Создаёт локальную папку CT в /mnt — nextExplorer сам покажет её как volume."""
    pct_exec(ctid, "mkdir", "-p", NEXTEXPLORER_LOCAL_FOLDER, timeout=15)
    pct_exec(ctid, "chown", "explorer:explorer",
             NEXTEXPLORER_LOCAL_FOLDER, timeout=15)
    pct_exec(ctid, "chmod", "755", NEXTEXPLORER_LOCAL_FOLDER, timeout=15)
    ok = pct_exec(
        ctid, "sh", "-c",
        f"test -d {NEXTEXPLORER_LOCAL_FOLDER} && echo yes",
        timeout=10,
    ).strip() == "yes"
    if not ok:
        return False, f"папка {NEXTEXPLORER_LOCAL_FOLDER} не создалась"
    return True, f"локальная папка {NEXTEXPLORER_LOCAL_NAME} в /mnt CT"


def samba_stack_running(ctid: int) -> bool:
    out = pct_exec(ctid, "docker", "inspect", "-f", "{{.State.Running}}",
                   "samba", timeout=15)
    return out.strip() == "true"


def samba_compose(password: str) -> str:
    return f"""# SMB-папка samohosting: данные в томе Samba-CT {SHARE_CT_PATH} (local-lvm).
# Доступ только пользователю samohosting по логину и паролю.
# Гостевой доступ отключён: в строке command ниже поле guest=no
# (-s "имя;путь;browse;readonly;guest;...").
# Чтобы включить гостя без пароля, добавьте в command -g "map to guest = Bad User"
# и замените "smb_share;/share;yes;no;no" на "smb_share;/share;yes;no;yes".
services:
  samba:
    restart: always
    container_name: samba
    ports:
      - "139:139"
      - "445:445"
    volumes:
      - {SHARE_CT_PATH}:/share
    image: {SAMBA_IMAGE}
    command: -g "force user = root" -u "samohosting;{password}" -s "smb_share;/share;yes;no;no"
"""


def samba_password() -> str:
    import secrets
    import string
    creds = read_credentials()
    existing = creds.get("samba") or {}
    password = existing.get("password") or "".join(
        secrets.choice(string.ascii_letters + string.digits)
        for _ in range(16))
    creds["samba"] = {"app": "samba", "name": "SMB Share",
                      "login": "samohosting", "password": password,
                      "url": existing.get("url") or ""}
    write_credentials(creds)
    return password


def ensure_samba_compose(ctid: int) -> tuple[bool, str, bool]:
    """Пишет актуальный compose.yaml (идемпотентно). Возвращает changed."""
    content = samba_compose(samba_password())
    target = f"{SAMBA_STACK_DIR}/compose.yaml"
    current = subprocess.run(
        ["pct", "exec", str(ctid), "--", "cat", target],
        capture_output=True, text=True,
    ).stdout
    if current == content:
        return True, "compose без изменений", False
    pct_exec(ctid, "mkdir", "-p", SAMBA_STACK_DIR, timeout=15)
    write = subprocess.run(
        ["pct", "exec", str(ctid), "--", "sh", "-c",
         f"cat > {target}"],
        input=content, text=True, capture_output=True,
    )
    if write.returncode != 0:
        return False, "не удалось записать compose-файл", False
    return True, "compose обновлён", True


def start_samba_stack(ctid: int) -> tuple[bool, str]:
    env = os.environ.copy()
    proxy_env(env)
    last_error = ""
    for attempt in range(1, 4):
        try:
            up = run_cancelable(
                ["pct", "exec", str(ctid), "--", "bash", "-c",
                 f"cd {SAMBA_STACK_DIR} && docker compose up -d --quiet-pull"],
                capture_output=True, text=True, timeout=900, env=env,
            )
        except subprocess.TimeoutExpired:
            return False, "SMB: таймаут запуска Samba"
        if up.returncode == 0:
            break
        tail = (up.stderr or up.stdout)[-400:]
        last_error = clean_error(tail)
        low = tail.lower()
        if attempt < 3 and any(marker in low
                               for marker in ADDON_TRANSIENT_MARKERS):
            time.sleep(5)
            continue
        return False, "SMB: docker compose: " + last_error
    else:
        return False, "SMB: docker compose: " + last_error

    for _ in range(40):
        if CANCEL.is_set():
            raise InstallCancelled()
        if samba_stack_running(ctid):
            probe = subprocess.run(
                ["pct", "exec", str(ctid), "--", "bash", "-c",
                 "timeout 2 bash -c '</dev/tcp/127.0.0.1/445'"],
                capture_output=True,
            )
            if probe.returncode == 0:
                break
        time.sleep(3)
    else:
        return False, "SMB: Samba не поднялась (порт 445)"
    return True, "стек Samba запущен"


def install_samba(ctid: int, containers: dict, catalog: dict, ref: str,
                  progress_cb=None, net_alloc: dict | None = None
                  ) -> tuple[bool, str]:
    """SMB Share = отдельный Docker-LXC с Dockge и единственным стеком samba."""
    log_path = LOG_DIR / "samba.log"
    if pct_status(ctid) is None:
        res = app_resources(catalog, "samba")
        if progress_cb:
            progress_cb(5, "создание Docker-контейнера")
        ok, message = run_base_container("samba", ctid, res, ref, log_path,
                                         net_alloc=net_alloc)
        if ok:
            if progress_cb:
                progress_cb(25, "установка Dockge")
            ok, message = run_addon("dockge", ctid, ref, log_path,
                                    progress_cb=progress_cb)
        if not ok:
            return False, "SMB: " + message
    else:
        names = pct_exec(ctid, "docker", "ps", "--format", "{{.Names}}",
                         timeout=15)
        if "dockge" not in (names or "").lower():
            if progress_cb:
                progress_cb(25, "установка Dockge")
            ok, message = run_addon("dockge", ctid, ref, log_path,
                                    progress_cb=progress_cb)
            if not ok:
                return False, "SMB: " + message

    if progress_cb:
        progress_cb(55, "том данных Samba (local-lvm)")
    ok, message = ensure_samba_volume(ctid)
    if not ok:
        return False, "SMB: " + message

    if progress_cb:
        progress_cb(65, "запись compose Samba")
    ok, message, _ = ensure_samba_compose(ctid)
    if not ok:
        return False, "SMB: " + message

    if progress_cb:
        progress_cb(70, "запуск Samba")
    ok, message = start_samba_stack(ctid)
    if not ok:
        return False, message

    ok, message = ensure_samba_service(ctid)
    if not ok:
        return False, "SMB: " + message

    with DATA_LOCK:
        containers["samba"] = resolve_entry("samba", ctid)
        save_json(CONTAINERS_FILE, containers)
    if progress_cb:
        progress_cb(97, "проверка SMB")
    return True, message


# Готовые compose-шаблоны для страницы conf2 (ссылки Dockge /compose/<stack>).
# Перенесены из старого start-samohosting (install.samohosting.ru): движок кладёт
# их в /opt/stacks Dockge-CT, но не запускает — пользователь стартует из Dockge.
DOCKGE_STACKS = {
    "openproject": """# Адрес Вашего OpenProject - http://$IP:1080
# Логин и пароль для первого входа: admin / admin
# О приложении: OpenProject — kanban | gantt | задачи | ведение проектов
# Страница проекта: https://github.com/opf/openproject
services:
  openproject:
    image: dockerhub.timeweb.cloud/openproject/community:13.4
    environment:
      - OPENPROJECT_SECRET_KEY_BASE=secret
      - OPENPROJECT_HOST__NAME=$IP:1080
      - OPENPROJECT_HTTPS=false
      - OPENPROJECT_MAIN__CONTENT__LANGUAGE=english
    volumes:
      - /opt/openproject/Files/AppData/openproject/pgdata:/var/openproject/pgdata
      - /opt/openproject/Files/AppData/openproject/logs:/var/log/supervisor
      - /opt/openproject/Files/AppData/openproject/static:/var/openproject/assets
    ports:
      - 1080:8080
    restart: unless-stopped
networks: {}
""",
    "dockur-windows": """# Адрес Вашего dockur-windows - http://$IP:8106
# По умолчанию создаётся пользователь USERNAME: samohosting / PASSWORD: samohosting
# О приложении: запуск виртуальной машины Windows в Docker-контейнере
# Страница проекта: https://github.com/dockur/windows
services:
  windowstinycore:
    image: dockerhub.timeweb.cloud/dockurr/windows
    container_name: windowstinycore
    environment:
      VERSION: core11
      REGION: en-US
      KEYBOARD: en-US
      DISK_SIZE: 10G
      RAM_SIZE: 4G
      CPU_CORES: "4"
      USERNAME: samohosting
      PASSWORD: samohosting
      KVM: "N"
    cap_add:
      - NET_ADMIN
    ports:
      - 8106:8006
      - 3319:3389/tcp
      - 3319:3389/udp
    stop_grace_period: 2m
networks: {}
""",
    "dockur-macos": """# Адрес Вашего dockur-macos - http://$IP:8107
# О приложении: запуск виртуальной машины macOS в Docker-контейнере
# Страница проекта: https://github.com/dockur/macos
services:
  macos:
    image: dockerhub.timeweb.cloud/dockurr/macos
    container_name: macos
    environment:
      VERSION: "13"
      KVM: "N"
    cap_add:
      - NET_ADMIN
    ports:
      - 8107:8006
      - 5900:5900/tcp
      - 5900:5900/udp
    stop_grace_period: 2m
networks: {}
""",
    "webtop": """# Адрес Вашего docker-webtop - http://$IP:3000
# О приложении: Webtop — Linux в браузере (linuxserver/docker-webtop)
# Страница проекта: https://github.com/linuxserver/docker-webtop
services:
  webtop:
    image: lscr.io/linuxserver/webtop:latest
    container_name: webtop
    security_opt:
      - seccomp:unconfined
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
      - TITLE=SAMOHOSTING
    volumes:
      - /opt/webtop/data:/config
      - /var/run/docker.sock:/var/run/docker.sock
    ports:
      - 3000:3000
      - 3001:3001
    shm_size: "1gb"
    restart: unless-stopped
networks: {}
""",
    "emulatorjs": """# Адрес панели настроек emulatorjs - http://$IP:3005
# Адрес игровой страницы emulatorjs - http://$IP:85
# О приложении: Emulatorjs — эмулятор ретро-игр в браузере
# Страница проекта: https://docs.linuxserver.io/images/docker-emulatorjs/
services:
  emulatorjs:
    image: lscr.io/linuxserver/emulatorjs:latest
    container_name: emulatorjs
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
      - SUBFOLDER=/
    volumes:
      - /opt/emulatorjs/config:/config
      - /opt/emulatorjs/data:/data
    ports:
      - 3005:3000
      - 85:80
    restart: unless-stopped
networks: {}
""",
    "libreoffice": """# Адрес Вашего LibreOffice - http://$IP:3006
# О приложении: офисные приложения в браузере (linuxserver/libreoffice)
# Страница проекта: https://docs.linuxserver.io/images/docker-libreoffice/
services:
  libreoffice:
    image: lscr.io/linuxserver/libreoffice:latest
    container_name: libreoffice
    security_opt:
      - seccomp:unconfined
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
    volumes:
      - /opt/libreoffice/config:/config
    ports:
      - 3006:3000
    restart: unless-stopped
networks: {}
""",
}


def ensure_dockge_stacks(ctid: int, host_ip: str | None = None) -> tuple[bool, str]:
    """Создаёт готовые compose-шаблоны в /opt/stacks Dockge-CT (без запуска)."""
    host_ip = host_ip or host_lan_ip()
    pct_exec(ctid, "mkdir", "-p", DOCKGE_STACKS_DIR, timeout=15)
    errors, updated = [], 0
    for name, template in DOCKGE_STACKS.items():
        content = template.replace("$IP", host_ip)
        target = f"{DOCKGE_STACKS_DIR}/{name}/compose.yaml"
        current = subprocess.run(
            ["pct", "exec", str(ctid), "--", "cat", target],
            capture_output=True, text=True,
        ).stdout
        if current == content:
            continue
        pct_exec(ctid, "mkdir", "-p", f"{DOCKGE_STACKS_DIR}/{name}", timeout=15)
        write = subprocess.run(
            ["pct", "exec", str(ctid), "--", "sh", "-c",
             f"cat > {target}"],
            input=content, text=True, capture_output=True,
        )
        if write.returncode != 0:
            errors.append(name)
        else:
            updated += 1
    if errors:
        return False, "не записаны compose: " + ", ".join(errors)
    total = len(DOCKGE_STACKS)
    suffix = f" (обновлено {updated})" if updated else ""
    return True, f"готовые compose для Dockge: {total} шт.{suffix}"


def run_install(app_id: str, ctid: int, res: dict, ref: str, log_path: Path,
                progress_cb=None, net_alloc: dict | None = None) -> tuple[bool, str]:
    script = f"{RAW_BASE}/{ref}/ct/{app_id}.sh"
    env = helper_env()
    env.update({
        "var_ctid": str(ctid),
        "var_hostname": app_id,
        "var_os": res.get("os") or "debian",
        "var_version": res.get("os_version") or "13",
        "var_cpu": str(res["cores"]),
        "var_ram": str(res["ram"]),
        "var_disk": str(res["disk"]),
        "var_unprivileged": unprivileged_value(res),
        "var_container_storage": "local-lvm",
        "var_template_storage": "local",
        "var_verbose": "yes",
        "mode": "default",
        "COMMUNITY_SCRIPTS_URL": f"{RAW_BASE}/{ref}",
        "COMMUNITY_SCRIPTS_CORE_URL": CORE_URL,
        "TERM": "xterm",
    })
    env.update(app_extra_env(app_id))
    add_net_env(env, net_alloc)
    proxy_env(env)

    stop = threading.Event()
    proxy = PROXY_ENV_URL or start_proxy_bridge()
    injector = threading.Thread(target=inject_proxy_into_container,
                                args=(ctid, proxy, stop), daemon=True)
    injector.start()

    def watch() -> None:
        last, phase = 0, "подготовка"
        moved = time.time()
        while not stop.is_set():
            new_pct, new_phase = detect_progress(log_path, last)
            if new_pct > last:
                last, phase = new_pct, new_phase
                moved = time.time()
            elif last < 96 and time.time() - moved > 20:
                # Долгая сборка (Immich/nextExplorer): прогресс медленно ползёт,
                # чтобы не выглядел как зависание.
                last += 1
                moved = time.time()
            if progress_cb:
                progress_cb(last, phase)
            stop.wait(1.0)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"# {now()} {app_id} ctid={ctid}\n# {script}\n")
            log.flush()
            try:
                result = run_cancelable(
                    ["timeout", "-k", "10", str(INSTALL_TIMEOUT),
                     "bash", "-c",
                     f'rm -f /tmp/selfhost-{app_id}.sh; '
                     f'curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 '
                     f'--connect-timeout 10 --max-time 120 '
                     f'{script} -o /tmp/selfhost-{app_id}.sh && '
                     f'bash /tmp/selfhost-{app_id}.sh default'],
                    input=app_stdin(app_id), text=True,
                    env=env, stdout=log, stderr=subprocess.STDOUT,
                    timeout=INSTALL_TIMEOUT + 30,
                )
            except subprocess.TimeoutExpired:
                log.write(f"\n# таймаут {INSTALL_TIMEOUT}s\n")
                return False, "таймаут установки"
            finally:
                log.flush()
            if result.returncode == 124:
                log.write(f"\n# таймаут {INSTALL_TIMEOUT}s\n")
                return False, "таймаут установки"
    finally:
        stop.set()
        watcher.join(timeout=2)
        injector.join(timeout=10)
        if proxy:
            cleanup_proxy_in_container(ctid)

    status = pct_status(ctid)
    if result.returncode == 0 and status is not None:
        return True, f"контейнер {ctid} создан ({status})"
    tail = log_path.read_text(errors="replace")[-4000:]
    return False, "ошибка: " + clean_error(tail)


def run_vm_install(app_id: str, vmid: int, res: dict, ref: str,
                   log_path: Path, progress_cb=None) -> tuple[bool, str]:
    """Создаёт VM через vm/<app>.sh Community Scripts в unattended-режиме."""
    if app_id == "netbird-server" and not os.environ.get("VM_NETBIRD_DOMAIN"):
        return False, "нужен публичный домен (VM_NETBIRD_DOMAIN) для NetBird"
    script = f"{RAW_BASE}/{ref}/vm/{app_id}.sh"
    env = helper_env()
    env.update({
        "VM_UNATTENDED": "1",
        "VM_VMID": str(vmid),
        "VM_HOSTNAME": app_id,
        "VM_CORES": str(res["cores"]),
        "VM_RAM": str(res["ram"]),
        "VM_DISK_SIZE": f"{res['disk']}G",
        "VM_STORAGE": pick_storage("images", "local-lvm"),
        "VM_ISO_STORAGE": pick_storage("iso", "local"),
        "VM_BRIDGE": default_bridge(),
        "VM_START": "yes",
        "var_verbose": "yes",
        "COMMUNITY_SCRIPTS_URL": f"{RAW_BASE}/{ref}",
        "COMMUNITY_SCRIPTS_CORE_URL": CORE_URL,
        "TERM": "xterm",
    })
    proxy_env(env)

    stop = threading.Event()

    def watch() -> None:
        last, phase = 0, "создание VM"
        moved = time.time()
        while not stop.is_set():
            new_pct, new_phase = detect_progress(log_path, last)
            if new_pct > last:
                last, phase = new_pct, new_phase
                moved = time.time()
            elif last < 96 and time.time() - moved > 20:
                last += 1
                moved = time.time()
            if progress_cb:
                progress_cb(last, phase)
            stop.wait(1.0)

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write(f"# {now()} {app_id} vmid={vmid}\n# {script}\n")
            log.flush()
            try:
                result = run_cancelable(
                    ["timeout", "-k", "10", str(INSTALL_TIMEOUT),
                     "bash", "-c",
                     f'rm -f /tmp/selfhost-{app_id}.sh; '
                     f'curl -fsSL --retry 5 --retry-all-errors --retry-delay 2 '
                     f'--connect-timeout 10 --max-time 120 '
                     f'{script} -o /tmp/selfhost-{app_id}.sh && '
                     f'bash /tmp/selfhost-{app_id}.sh default'],
                    input=app_stdin(app_id), text=True,
                    env=env, stdout=log, stderr=subprocess.STDOUT,
                    timeout=INSTALL_TIMEOUT + 30,
                )
            except subprocess.TimeoutExpired:
                log.write(f"\n# таймаут {INSTALL_TIMEOUT}s\n")
                return False, "таймаут создания VM"
            finally:
                log.flush()
            if result.returncode == 124:
                log.write(f"\n# таймаут {INSTALL_TIMEOUT}s\n")
                return False, "таймаут создания VM"
    finally:
        stop.set()
        watcher.join(timeout=2)

    status = qm_status(vmid)
    if result.returncode == 0 and status is not None:
        message = f"VM {vmid} создана ({status})"
        if app_id in VM_MANUAL_APPS:
            message += "; завершите установку в консоли Proxmox"
        return True, message
    tail = log_path.read_text(errors="replace")[-4000:]
    return False, "ошибка VM: " + clean_error(tail)


# --- Dashy ------------------------------------------------------------------

PROXMOX_MARK = "IP_ВАШЕГО_PROXMOX"


# --- Uptime Kuma: автодобавление мониторов ----------------------------------

KUMA_MONITOR_DEFAULTS = {
    "type": "http",
    "parent": None,
    "wsSubprotocol": "",
    "method": "GET",
    "protocol": None,
    "location": "world",
    "ipFamily": None,
    "interval": 60,
    "retryInterval": 60,
    "resendInterval": 0,
    "maxretries": 2,
    "retryOnlyOnStatusCodeFailure": False,
    "notificationIDList": {},
    "ignoreTls": True,
    "upsideDown": False,
    "expiryNotification": False,
    "domainExpiryNotification": True,
    "maxredirects": 10,
    "accepted_statuscodes": ["200-399"],
    "saveResponse": False,
    "saveErrorResponse": True,
    "responseMaxLength": 1024,
    "dns_resolve_type": "A",
    "dns_resolve_server": "",
    "docker_container": "",
    "docker_host": None,
    "proxyId": None,
    "basic_auth_user": "",
    "basic_auth_pass": "",
    "bearer_token": "",
    "mqttUsername": "",
    "mqttPassword": "",
    "mqttTopic": "",
    "mqttWebsocketPath": "",
    "mqttSuccessMessage": "",
    "mqttCheckType": "keyword",
    "authMethod": None,
    "oauth_auth_method": "client_secret_basic",
    "httpBodyEncoding": "json",
    "kafkaProducerBrokers": [],
    "kafkaProducerSaslOptions": {"mechanism": "None"},
    "cacheBust": False,
    "kafkaProducerSsl": False,
    "kafkaProducerAllowAutoTopicCreation": False,
    "gamedigGivenPortOnly": True,
    "gamedigToken": "",
    "remote_browser": None,
    "screenshot_delay": 0,
    "rabbitmqNodes": [],
    "rabbitmqUsername": "",
    "rabbitmqPassword": "",
    "conditions": [],
    "system_service_name": "",
    "sshAuthMethod": "password",
    "ntpStratumThreshold": 5,
    "ntpTimeOffsetThreshold": 1000,
    "ntpRootDispersionThreshold": 500,
    "active": True,
}


def kuma_socket_ready(ctid: int) -> bool:
    out = pct_exec(ctid, "curl", "-s", "-m", "3",
                   "http://127.0.0.1:3001/socket.io/?EIO=4&transport=polling",
                   timeout=8)
    return out.startswith("0{")


def ensure_kuma_ready(ctid: int) -> bool:
    """Uptime Kuma 2.x при первом старте ждёт выбора БД: задаём SQLite."""
    if kuma_socket_ready(ctid):
        return True
    pct_exec(
        ctid, "sh", "-c",
        "mkdir -p /opt/uptime-kuma/data && "
        "[ -f /opt/uptime-kuma/data/db-config.json ] || "
        'printf \'{"type":"sqlite"}\' > /opt/uptime-kuma/data/db-config.json',
        timeout=15,
    )
    pct_exec(ctid, "systemctl", "restart", "uptime-kuma", timeout=30)
    for _ in range(30):
        if kuma_socket_ready(ctid):
            return True
        time.sleep(2)
    return False


def configure_uptimekuma(ctid: int, containers: dict, host_ip: str,
                         catalog: dict | None = None) -> tuple[bool, str]:
    if not ensure_kuma_ready(ctid):
        return False, "Uptime Kuma не отвечает на 3001"
    creds = read_credentials()
    entry = creds.get("uptimekuma") or {}
    password = entry.get("password") or ""
    if not password:
        import secrets
        import string
        password = "Kuma-" + "".join(
            secrets.choice(string.ascii_letters + string.digits)
            for _ in range(16))
    user = entry.get("login") or entry.get("user") or "admin"

    names = {app.get("id"): app.get("name", app.get("id"))
             for app in (catalog or {}).get("apps", [])}
    monitors = []
    for app, info in sorted(containers.items()):
        if not isinstance(info, dict):
            continue
        if app == "samba":
            ip = info.get("ip")
            if ip:
                monitors.append({
                    **KUMA_MONITOR_DEFAULTS,
                    "type": "port",
                    "name": "SMB Share (445)",
                    "hostname": ip,
                    "port": 445,
                })
            continue
        url = info.get("url")
        if not url:
            continue
        monitors.append({
            **KUMA_MONITOR_DEFAULTS,
            "name": names.get(app, app),
            "url": url,
        })
    if host_ip:
        monitors.append({
            **KUMA_MONITOR_DEFAULTS,
            "name": "Proxmox VE",
            "url": f"https://{host_ip}:8006",
        })

    write = subprocess.run(
        ["pct", "exec", str(ctid), "--", "sh", "-c",
         "cat > /tmp/kuma-monitors.js"],
        input=UPTIME_KUMA_JS, text=True, capture_output=True,
    )
    if write.returncode != 0:
        return False, "не удалось записать скрипт мониторов"
    payload = {
        "url": "http://127.0.0.1:3001",
        "username": user,
        "password": password,
        "monitors": monitors,
    }
    result = subprocess.run(
        ["pct", "exec", str(ctid), "--", "node", "/tmp/kuma-monitors.js"],
        input=json.dumps(payload, ensure_ascii=False), text=True,
        capture_output=True, timeout=180,
    )
    if result.returncode != 0:
        message = clean_error(result.stderr or result.stdout)
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with (LOG_DIR / "uptimekuma-monitors.log").open("a", encoding="utf-8") as log:
                log.write(f"{now()} ошибка: {message}\n")
        except OSError:
            pass
        return False, "мониторы не добавлены: " + message
    try:
        data = json.loads(result.stdout.strip().splitlines()[-1])
        added = data.get("added") or []
        total = data.get("total", len(monitors))
    except Exception:
        added, total = [], len(monitors)
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with (LOG_DIR / "uptimekuma-monitors.log").open("a", encoding="utf-8") as log:
            log.write(f"{now()} мониторы: всего {total}, добавлено "
                      f"{len(added)} ({', '.join(added)})\n")
    except OSError:
        pass
    creds = read_credentials()
    kuma_url = (containers.get("uptimekuma") or {}).get("url") or ""
    creds["uptimekuma"] = {"app": "uptimekuma", "name": "Uptime Kuma",
                           "login": user, "password": password,
                           "url": kuma_url}
    write_credentials(creds)
    return True, f"мониторов в Uptime Kuma: {total} (добавлено {len(added)})"


# --- Доступы: собираем только пароли, созданные при установке ---------------

def provision_credentials(containers: dict, catalog: dict | None = None) -> list[dict]:
    """Собирает готовые пароли приложений в единый файл доступов.

    Сервисы с первичной регистрацией (Immich, Jellyfin, Runtipi, Dockge,
    nextExplorer) не трогаем — пользователь создаёт аккаунт сам при первом
    входе. Забираем только сгенерированное при установке/нашей конфигурацией:
    qBittorrent (/root/qbittorrent.creds), Samba, Uptime Kuma и ONLYOFFICE
    (URL и JWT-секрет из local.json).
    """
    creds = read_credentials()
    # Если контейнер приложения удалён, его строка в файле доступов устарела.
    for app, info in (("qbittorrent", containers.get("qbittorrent")),
                      ("uptimekuma", containers.get("uptimekuma")),
                      ("samba", containers.get("samba")),
                      ("onlyoffice", containers.get("onlyoffice"))):
        ctid = (info or {}).get("ctid")
        if not (ctid and pct_status(int(ctid)) is not None):
            creds.pop(app, None)
    info = containers.get("qbittorrent") or {}
    ctid = info.get("ctid")
    if ctid and pct_status(int(ctid)) is not None:
        raw = pct_exec(int(ctid), "cat", "/root/qbittorrent.creds")
        user, password = "admin", ""
        for line in raw.splitlines():
            low = line.lower()
            if low.startswith("username:"):
                user = line.split(":", 1)[1].strip() or user
            elif low.startswith("password:"):
                password = line.split(":", 1)[1].strip()
        if password:
            creds["qbittorrent"] = {"app": "qbittorrent", "name": "qBittorrent",
                                    "login": user, "password": password,
                                    "url": info.get("url") or ""}
    samba = containers.get("samba") or {}
    if creds.get("samba") and samba.get("smb"):
        creds["samba"]["url"] = samba["smb"]
    kuma = containers.get("uptimekuma") or {}
    if creds.get("uptimekuma") and kuma.get("url"):
        creds["uptimekuma"]["url"] = kuma["url"]
    oo = containers.get("onlyoffice") or {}
    oo_ctid = oo.get("ctid")
    if oo_ctid and pct_status(int(oo_ctid)) is not None:
        oo_secret = ""
        if pct_status(int(oo_ctid)) == "running":
            oo_secret = read_onlyoffice_secret(int(oo_ctid))
        elif isinstance(creds.get("onlyoffice"), dict):
            oo_secret = creds["onlyoffice"].get("secret") or ""
        oo_url = onlyoffice_url(oo)
        if oo_secret and oo_url:
            creds["onlyoffice"] = {
                "app": "onlyoffice", "name": "ONLYOFFICE",
                "url": oo_url, "secret": oo_secret,
            }
        else:
            creds.pop("onlyoffice", None)
    allowed = {"qbittorrent", "samba", "uptimekuma", "onlyoffice"}
    for key in list(creds):
        if key not in allowed:
            del creds[key]
    write_credentials(creds, containers, catalog)
    return credential_entries(creds, containers, catalog)


def credential_entries(creds: dict, containers: dict | None = None,
                       catalog: dict | None = None) -> list[dict]:
    entries = []
    for app in CREDENTIAL_ORDER:
        item = creds.get(app)
        if app == "onlyoffice":
            if not isinstance(item, dict) or not item.get("secret"):
                continue
            entries.append({
                "app": app,
                "name": item.get("name") or CREDENTIAL_NAMES.get(app, app),
                "login": "",
                "password": "",
                "secret": item.get("secret", ""),
                "url": item.get("url") or "",
            })
            continue
        if not isinstance(item, dict) or not item.get("password"):
            continue
        entries.append({
            "app": app,
            "name": item.get("name") or CREDENTIAL_NAMES.get(app, app),
            "login": item.get("login") or item.get("user") or "",
            "password": item.get("password", ""),
            "url": item.get("url") or "",
        })
    return entries


def kuma_key_works(kuma_url: str, key: str) -> bool:
    try:
        url = kuma_url.rstrip("/") + "/metrics"
        res = subprocess.run(
            ["curl", "--noproxy", "*", "-fsS", "--max-time", "10",
             "-u", f":{key}", "-o", "/dev/null", "-w", "%{http_code}", url],
            capture_output=True, text=True, timeout=15,
        )
        return res.returncode == 0 and res.stdout.strip() == "200"
    except Exception:
        return False


def ensure_kuma_dashboard_key(kuma_ctid: int, kuma_url: str) -> str | None:
    """Возвращает API-ключ Uptime Kuma для виджета Dashy (создаёт при необходимости)."""
    try:
        cached = KUMA_API_KEY_FILE.read_text().strip()
        if cached and kuma_key_works(kuma_url, cached):
            return cached
    except OSError:
        pass
    creds = read_credentials()
    entry = creds.get("uptimekuma") or {}
    username = entry.get("login") or entry.get("user") or "admin"
    password = entry.get("password") or ""
    if not password:
        return None
    try:
        write_script = subprocess.run(
            ["pct", "exec", str(kuma_ctid), "--", "sh", "-c",
             "cat > /tmp/kuma-apikey.js"],
            input=KUMA_APIKEY_JS, text=True, capture_output=True, timeout=30,
        )
        if write_script.returncode != 0:
            return None
        payload = {
            "url": "http://127.0.0.1:3001",
            "username": username,
            "password": password,
            "name": "Dashy dashboard",
        }
        result = subprocess.run(
            ["pct", "exec", str(kuma_ctid), "--", "node", "/tmp/kuma-apikey.js"],
            input=json.dumps(payload), text=True, capture_output=True, timeout=90,
        )
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout.strip().splitlines()[-1])
        key = str(data.get("key") or "").strip()
        if not data.get("ok") or not key:
            return None
        KUMA_API_KEY_FILE.write_text(key + "\n", encoding="utf-8")
        KUMA_API_KEY_FILE.chmod(0o600)
        return key if kuma_key_works(kuma_url, key) else None
    except Exception:
        return None


def add_uptimekuma_widget(doc: dict, kuma_url: str, api_key: str) -> None:
    """Вставляет секцию с виджетом Uptime Kuma перед секцией «Мониторинги»."""
    section = {
        "name": "Мониторинг сервисов",
        "icon": "fas fa-heartbeat",
        "displayData": {"cols": 1, "rows": 2},
        "widgets": [{
            "type": "uptime-kuma",
            "useProxy": True,
            "updateInterval": 30,
            "options": {
                "url": kuma_url.rstrip("/") + "/metrics",
                "apiKey": api_key,
            },
        }],
    }
    sections = [s for s in (doc.get("sections") or [])
                if s.get("name") != "Мониторинг сервисов"]
    index = next((i for i, s in enumerate(sections)
                  if s.get("name") == "Мониторинги"), len(sections))
    sections.insert(index, section)
    doc["sections"] = sections


def fetch_dashboard_yaml(url: str, dest: Path) -> dict | None:
    """Скачивает YAML конфига Dashy (с учётом прокси движка)."""
    try:
        env = os.environ.copy()
        proxy_env(env)
        dest.parent.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            ["curl", "-fsSL", "--retry", "4", "--retry-delay", "2",
             "--retry-all-errors", "--connect-timeout", "10",
             "--max-time", "20", "--retry-max-time", "90",
             url, "-o", str(dest)],
            capture_output=True, text=True, timeout=110, env=env,
        )
        if result.returncode != 0:
            return None
        import yaml
        return yaml.safe_load(dest.read_text())
    except Exception:
        return None


def fetch_dashboard_conf() -> dict | None:
    return fetch_dashboard_yaml(DASHBOARD_CONF_URL, STATE_DIR / "dashboard-conf.yml")


def dashboard_page_url(path: str) -> str | None:
    """URL файла дополнительной страницы Dashy (pages[].path).

    Локальные пути (/conf2.yml, conf2.yml) лежат рядом с dashboard-conf.yml
    в том же репозитории; полные http(s)-URL оставляем как есть.
    """
    path = str(path or "").strip()
    if not path:
        return None
    if path.startswith(("http://", "https://")):
        return path
    base = DASHBOARD_CONF_URL.rsplit("/", 1)[0]
    return base + "/" + path.lstrip("/")


def rewrite_dashboard_labels(doc: dict, nextexplorer_url: str | None) -> None:
    """Косметические переименования пунктов шаблона (например File Browser → nextExplorer)."""
    if not nextexplorer_url:
        return
    for section in doc.get("sections") or []:
        for key in ("items", "filteredItems"):
            for item in section.get(key) or []:
                if item.get("url") == nextexplorer_url:
                    item["title"] = "nextExplorer"
                    item["description"] = \
                        "файловый менеджер с доступом к общей папке"
                    item["icon"] = "https://cdn.jsdelivr.net/gh/" \
                        "walkxcode/dashboard-icons/png/nextexplorer.png"


def push_dashy_file(dashy_ctid: int, local_path: Path, remote_name: str) -> bool:
    """Кладёт файл в /opt/dashy/user-data/<remote_name> (с запасным путём)."""
    content = local_path.read_text(encoding="utf-8")
    target = f"/opt/dashy/user-data/{remote_name}"
    pct_exec(dashy_ctid, "mkdir", "-p", "/opt/dashy/user-data", timeout=10)
    for attempt in range(10):
        result = subprocess.run(
            ["pct", "push", str(dashy_ctid), str(local_path), target],
            capture_output=True, text=True,
        )
        if result.returncode == 0:
            return True
        fallback = subprocess.run(
            ["pct", "exec", str(dashy_ctid), "--", "sh", "-c",
             f"cat > {target}"],
            input=content, capture_output=True, text=True,
        )
        if fallback.returncode == 0:
            return True
        time.sleep(3)
    return False


RUNTIPI_PORT_SLUGS = {1001: "filebrowser-quantum"}

# Слаги Runtipi не всегда совпадают с id приложения в каталоге Community Scripts.
APP_SLUG_ALIASES = {
    "uptime-kuma": "uptimekuma",
    "adguard-home": "adguard",
    "qbit": "qbittorrent",
}


def match_app(slug: str, urls_by_app: dict) -> str | None:
    """Находит установленное приложение по слагу Runtipi (uptime-kuma → uptimekuma)."""
    if slug in urls_by_app:
        return slug
    alias = APP_SLUG_ALIASES.get(slug)
    if alias and alias in urls_by_app:
        return alias
    normalized = {app.replace("-", ""): app for app in urls_by_app}
    compact = slug.replace("-", "")
    return normalized.get(compact)


def rewrite_url(url: str, urls_by_app: dict, urls_by_port: dict, host_ip: str) -> str | None:
    if not url:
        return url
    if PROXMOX_MARK in url:
        return re.sub(r"https?://[^/]*" + PROXMOX_MARK + r"[^/]*", f"https://{host_ip}:8006", url)
    if "localhost" not in url:
        return url

    runtipi = urls_by_app.get("runtipi")

    match = re.search(r"/app-store/migrated/([a-z0-9-]+)", url)
    if match:
        app_id = match_app(match.group(1), urls_by_app)
        if app_id:
            base = urls_by_app[app_id]
            rest = url.split(match.group(0), 1)[1]
            return base + rest
        if runtipi:
            return runtipi + match.group(0)
        return url

    match = re.search(r"localhost:(\d+)", url)
    if match:
        port = int(match.group(1))
        rest = url.split(f"localhost:{port}", 1)[1]
        # SMB-пункт шаблона ведёт на страницу стека в Dockge.
        if rest.startswith("/compose/samba") and "samba" in urls_by_app:
            return urls_by_app["samba"]
        # Файл-браузер в шаблоне — старый стек/порт; ведём на nextExplorer.
        if port == 1001 and "nextexplorer" in urls_by_app:
            return urls_by_app["nextexplorer"]
        if rest.startswith("/compose/filebrowser") and "nextexplorer" in urls_by_app:
            return urls_by_app["nextexplorer"]
        base = urls_by_port.get(port)
        if base:
            return base + rest
        if runtipi:
            slug = RUNTIPI_PORT_SLUGS.get(port)
            if slug:
                return f"{runtipi}/app-store/migrated/{slug}"
            return runtipi
        return url

    if re.fullmatch(r"https?://localhost/?", url):
        return runtipi or url
    return url


def rewrite_sections(sections, urls_by_app, urls_by_port, host_ip):
    kept_sections = []
    for section in sections or []:
        for key in ("items", "filteredItems"):
            if key not in section:
                continue
            kept = []
            for item in section.get(key) or []:
                new_url = rewrite_url(item.get("url", ""), urls_by_app,
                                      urls_by_port, host_ip)
                if new_url is None:
                    continue
                if new_url:
                    item["url"] = new_url
                kept.append(item)
            section[key] = kept
        if section.get("items") or section.get("filteredItems"):
            kept_sections.append(section)
    return kept_sections


def configure_dashy(dashy_ctid: int, containers: dict, host_ip: str,
                   catalog: dict | None = None) -> str:
    import yaml
    doc = fetch_dashboard_conf()
    if not doc:
        return "конфиг дашборда не загружен"

    urls_by_app, urls_by_port = {}, {}
    for app, info in containers.items():
        url = (info or {}).get("url")
        if not url:
            continue
        urls_by_app[app] = url
        if app == "samba":
            # Это deep-link на страницу стека в Dockge, а не база порта 5001.
            continue
        match = re.match(r"http://[^:]+:(\d+)", url)
        if match:
            urls_by_port[int(match.group(1))] = url

    doc["sections"] = rewrite_sections(
        doc.get("sections"), urls_by_app, urls_by_port, host_ip)
    for page in doc.get("pages") or []:
        if isinstance(page, dict) and "sections" in page:
            page["sections"] = rewrite_sections(
                page.get("sections"), urls_by_app, urls_by_port, host_ip)

    # Пункт «Веб-файл браузер» из шаблона — теперь nextExplorer.
    nextexplorer_url = urls_by_app.get("nextexplorer")
    rewrite_dashboard_labels(doc, nextexplorer_url)

    # Дополнительные страницы Dashy (pages[].path, например /conf2.yml):
    # забираем из того же каталога репозитория, переписываем localhost-ссылки
    # и кладём рядом с conf.yml в /opt/dashy/user-data/.
    page_files = []      # (имя файла в user-data, локальный путь)
    page_docs = []
    warnings = []
    pages_dir = STATE_DIR / "dashy-pages"
    seen_pages = set()
    for page in doc.get("pages") or []:
        if not isinstance(page, dict):
            continue
        path = str(page.get("path") or "").strip()
        if not path or path.startswith(("http://", "https://")):
            continue
        url = dashboard_page_url(path)
        if not url:
            continue
        filename = os.path.basename(url.split("?", 1)[0].split("#", 1)[0])
        if not filename or filename in seen_pages:
            continue
        seen_pages.add(filename)
        local = pages_dir / filename
        page_doc = fetch_dashboard_yaml(url, local)
        if not isinstance(page_doc, dict):
            warnings.append(f"страница {path} не загружена")
            continue
        page_doc["sections"] = rewrite_sections(
            page_doc.get("sections"), urls_by_app, urls_by_port, host_ip)
        rewrite_dashboard_labels(page_doc, nextexplorer_url)
        local.write_text(yaml.safe_dump(page_doc, allow_unicode=True,
                                        sort_keys=False), encoding="utf-8")
        page_files.append((filename, local))
        page_docs.append(page_doc)

    # Виджет Uptime Kuma по умолчанию (если Kuma установлена вместе с Dashy).
    kuma_widget_added = False
    kuma_info = containers.get("uptimekuma") or {}
    kuma_url = kuma_info.get("url")
    if kuma_info.get("ctid") and kuma_url:
        kuma_key = ensure_kuma_dashboard_key(int(kuma_info["ctid"]), kuma_url)
        if kuma_key:
            add_uptimekuma_widget(doc, kuma_url, kuma_key)
            kuma_widget_added = True
        else:
            warnings.append("Uptime Kuma: не удалось создать API-ключ для виджета")

    # Ссылки на установленные приложения, которых нет в шаблоне.
    used = set()
    for section in doc.get("sections") or []:
        for key in ("items", "filteredItems"):
            for item in section.get(key) or []:
                if item.get("url"):
                    used.add(item["url"])
    names = {app.get("id"): app.get("name", app.get("id"))
             for app in (catalog or {}).get("apps", [])}
    extra = []
    for app, url in sorted(urls_by_app.items()):
        if url in used:
            continue
        extra.append({
            "title": names.get(app, app),
            "description": f"установлено движком ({app})",
            "icon": "fas fa-cube",
            "url": url,
            "target": "newtab",
        })
        used.add(url)
    nextexplorer_info = containers.get("nextexplorer") or {}
    next_url = (nextexplorer_info or {}).get("url")
    if next_url and CREDENTIALS_PUBLIC_TXT.exists():
        # nextExplorer работает относительно VOLUME_ROOT=/mnt → путь без mnt.
        cred_url = next_url.rstrip("/") + "/open/credentials/credentials.txt"
        if cred_url not in used:
            extra.append({
                "title": "Пароли, IP-адреса и порты",
                "description": "логины, пароли, IP-адреса и порты сервисов",
                "icon": "fas fa-key",
                "url": cred_url,
                "target": "newtab",
            })
            used.add(cred_url)

    samba_info = containers.get("samba") or {}
    smb_url = samba_info.get("smb")
    if smb_url and smb_url not in used:
        extra.append({
            "title": "SMB Share (сеть)",
            "description": "сетевая папка smb_share: торренты и общие файлы",
            "icon": "https://raw.githubusercontent.com/samohosting-ru/"
                    "samohosting-isov2/main/icons/smbfolder.png",
            "url": smb_url,
            "target": "newtab",
        })
        used.add(smb_url)
    if extra:
        doc.setdefault("sections", []).append({
            "name": "Установленные приложения",
            "icon": "fas fa-server",
            "items": extra,
        })

    rendered = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    tmp = STATE_DIR / "dashy-conf.yml"
    tmp.write_text(rendered)

    if not push_dashy_file(dashy_ctid, tmp, "conf.yml"):
        return "не удалось записать конфиг дашборда"
    pushed_pages = 0
    for filename, local in page_files:
        if push_dashy_file(dashy_ctid, local, filename):
            pushed_pages += 1
        else:
            warnings.append(f"не удалось записать {filename}")
    pct_exec(dashy_ctid, "systemctl", "restart", "dashy")
    links = sum(len(section.get("items") or []) + len(section.get("filteredItems") or [])
                for section in doc.get("sections") or [])
    for page in page_docs:
        links += sum(len(section.get("items") or []) + len(section.get("filteredItems") or [])
                     for section in page.get("sections") or [])
    msg = f"дашборд настроен: {links} ссылок"
    if pushed_pages:
        msg += f", страниц: {pushed_pages}"
    if kuma_widget_added:
        msg += ", виджет Uptime Kuma"
    if warnings:
        msg += "; " + "; ".join(warnings)
    return msg


# --- main -------------------------------------------------------------------

def sync_containers(containers: dict, catalog: dict) -> None:
    """Обновляет IP/URL известных установленных контейнеров и чистит удалённые.

    Источник истины — containers.json: запись появляется только после успешного
    окончания установки. Автопоиск по одному имени из pct/qm list убран, иначе
    оставшийся после сбоя контейнер ошибочно считался установленным.
    """
    app_types = {app["id"]: (app.get("type") or "ct")
                 for app in catalog.get("apps", [])}
    for app, info in list(containers.items()):
        if not isinstance(info, dict):
            continue
        if app_types.get(app) == "vm" or info.get("vmid"):
            vmid = info.get("vmid")
            status = qm_status(int(vmid)) if vmid else None
            if status == "running":
                containers[app] = resolve_vm_entry(app, int(vmid))
            elif status is None and vmid:
                # VM удалена (например, после неудачной установки) — запись не нужна.
                del containers[app]
            continue
        ctid = info.get("ctid")
        status = pct_status(int(ctid)) if ctid else None
        if status == "running":
            containers[app] = resolve_entry(app, int(ctid))
        elif status is None and ctid:
            # Контейнер удалён (например, после неудачной установки) — запись не нужна.
            del containers[app]
        # Остановленный контейнер оставляем как есть: адрес пригодится после старта.
    save_json(CONTAINERS_FILE, containers)


def default_parallelism() -> int:
    """Сколько приложений ставить одновременно.

    SELFHOST_PARALLEL (если задан) важнее. Иначе — адаптивно:
    min(4, vCPU // 2, RAM_GB // 4), но не меньше 1.
    На 12 vCPU / 15 GB получается 3.
    """
    raw = os.environ.get("SELFHOST_PARALLEL", "").strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cpu = os.cpu_count() or 2
    ram_gb = 4
    try:
        import re as _re
        match = _re.search(r"MemTotal:\s+(\d+)", Path("/proc/meminfo").read_text())
        if match:
            ram_gb = int(match.group(1)) // (1024 * 1024)
    except OSError:
        pass
    by_cpu = max(1, cpu // 2)
    by_ram = max(1, ram_gb // 4)
    return max(1, min(4, by_cpu, by_ram))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apps", required=True, help="список слагов через запятую")
    parser.add_argument("--name", default="набор")
    args = parser.parse_args()

    requested = [app.strip() for app in args.apps.split(",") if app.strip()]
    apps = [app for app in requested if app not in DASHBOARD_APPS]
    apps += [app for app in requested if app in DASHBOARD_APPS]

    ensure_diagnostics_off()
    ensure_noninteractive_tools()
    # Файл отмены мог остаться от прошлого запуска; новый запуск стартует чисто.
    try:
        CANCEL_FILE.unlink()
    except OSError:
        pass
    CANCEL.clear()
    with _PROCS_LOCK:
        _ACTIVE_PROCS.clear()

    def _on_cancel_signal(signum, frame):
        CANCEL.set()

    try:
        signal.signal(signal.SIGTERM, _on_cancel_signal)
        signal.signal(signal.SIGINT, _on_cancel_signal)
    except (ValueError, OSError):
        pass
    cancel_stop = threading.Event()
    threading.Thread(target=cancel_watcher, args=(cancel_stop,),
                     daemon=True, name="cancel-watcher").start()
    catalog = load_json(CATALOG_FILE, {})
    containers = load_json(CONTAINERS_FILE, {})
    for app, info in list(containers.items()):
        if isinstance(info, int):
            containers[app] = {"ctid": info, "ip": None, "url": None}
    ref = upstream_ref()

    sync_containers(containers, catalog)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    parallel = default_parallelism()
    # VM-скрипты community-scripts ставят пакеты на хост (apt/libguestfs) —
    # при параллельном запуске нескольких VM возможны конфликты apt-lock.
    if any(app_resources(catalog, app)["type"] == "vm" for app in apps):
        parallel = 1
    state = {
        "running": True,
        "pid": os.getpid(),
        "name": args.name,
        "started_at": now(),
        "finished_at": None,
        "current": None,
        "parallel": parallel,
        "progress": 0,
        "eta_seconds": None,
        "apps": [{"id": app, "status": "queued", "ctid": None, "message": ""}
                 for app in apps],
        "summary": {"ok": 0, "failed": 0, "skipped": 0,
                    "unsupported": 0, "cancelled": 0},
    }
    write_state(state)
    start_proxy_bridge()

    host_ips = subprocess.run(["hostname", "-I"], capture_output=True,
                              text=True).stdout.split()
    host = host_ips[0] if host_ips else ""

    started_ts = time.time()
    reserved_ctids: set[int] = set()
    reserved_ips: set[str] = set()

    def recalc_locked() -> None:
        total = max(1, len(state["apps"]))
        acc = 0.0
        for item in state["apps"]:
            st = item.get("status")
            if st in ("ok", "failed", "skipped", "unsupported", "cancelled"):
                acc += 1.0
            elif st == "running":
                acc += (item.get("progress") or 0) / 100.0
        overall = int(acc / total * 100)
        state["progress"] = overall
        elapsed = time.time() - started_ts
        state["eta_seconds"] = (int(elapsed * (100 - overall) / max(overall, 1))
                                if overall >= 10 and elapsed >= 15 else None)

    def make_progress(app_id: str):
        def callback(pct: int, phase: str) -> None:
            with STATE_LOCK:
                for item in state["apps"]:
                    if item["id"] == app_id:
                        item["progress"] = pct
                        item["phase"] = phase
                recalc_locked()
                write_state(state)
        return callback

    def update(app_id: str, **fields) -> None:
        with STATE_LOCK:
            for item in state["apps"]:
                if item["id"] == app_id:
                    item.update(fields)
            recalc_locked()
            write_state(state)

    def bump(key: str) -> None:
        with STATE_LOCK:
            state["summary"][key] += 1

    def set_current(app_id, value=True) -> None:
        with STATE_LOCK:
            if value:
                state["current"] = app_id
            elif state.get("current") == app_id:
                state["current"] = None

    def app_final_status(app_id: str):
        with STATE_LOCK:
            for item in state["apps"]:
                if item["id"] == app_id:
                    return item.get("status")
        return None

    def process_app(app: str) -> None:
        if CANCEL.is_set():
            raise InstallCancelled()
        with DATA_LOCK:
            existing = dict(containers.get(app) or {})
        ctid = existing.get("ctid")
        res = app_resources(catalog, app)
        is_vm = res["type"] == "vm"

        if app == "samba":
            with DATA_LOCK:
                existing = dict(containers.get("samba") or {})
            ctid = existing.get("ctid")
            existed_before = bool(ctid) and pct_status(int(ctid)) is not None
            running = existed_before and samba_stack_running(int(ctid))
            if running:
                with DATA_LOCK:
                    ok_ip, ip_info = assign_static_ip(int(ctid), containers)
                    log_network(app, int(ctid), ok_ip, ip_info)
                    containers["samba"] = resolve_entry("samba", int(ctid))
                    save_json(CONTAINERS_FILE, containers)
                ok_v, msg_v = ensure_samba_volume(int(ctid))
                if not ok_v:
                    update(app, status="failed", message="SMB: " + msg_v,
                           progress=100, phase="")
                    bump("failed")
                    return
                ok_c, msg_c, changed = ensure_samba_compose(int(ctid))
                if ok_c:
                    ok_s, msg_s = start_samba_stack(int(ctid))
                else:
                    ok_s, msg_s = ok_c, msg_c
                if ok_s:
                    ok_s, msg_s = ensure_samba_service(int(ctid))
                if not ok_s:
                    update(app, status="failed", message=msg_s, progress=100,
                           phase="")
                    bump("failed")
                    return
                with DATA_LOCK:
                    samba_ip = (containers.get("samba") or {}).get("ip") or ""
                ok_m, msg_m = ensure_host_smb_mount(samba_ip, samba_password())
                if not ok_m:
                    log_engine_note("samba", msg_m)
                suffix = "; compose обновлён" if changed else ""
                if ok_m:
                    suffix += f"; {msg_m}"
                else:
                    suffix += f"; {msg_m}"
                update(app, status="skipped", ctid=int(ctid),
                       ip=samba_ip,
                       port=service_port("samba",
                                         containers.get("samba") or {}),
                       message=f"уже установлен (CT {ctid}){suffix}")
                bump("skipped")
                return
            with DATA_LOCK:
                if not ctid:
                    try:
                        ctid = next_ctid(used_ids(containers, reserved_ctids))
                    except RuntimeError as exc:
                        update(app, status="failed", message=str(exc))
                        bump("failed")
                        return
                    reserved_ctids.add(int(ctid))
                try:
                    net_alloc = reserve_static_ip(int(ctid), containers,
                                                  reserved_ips)
                except RuntimeError as exc:
                    update(app, status="failed", message=str(exc),
                           progress=100, phase="")
                    bump("failed")
                    return
            set_current(app, True)
            cb = make_progress(app)
            update(app, status="running", ctid=ctid,
                   ip=net_alloc["ip"],
                   message="создаём Docker-контейнер…", progress=5,
                   phase="SMB Share")
            ok, message = install_samba(int(ctid), containers, catalog, ref,
                                        progress_cb=cb, net_alloc=net_alloc)
            if ok and CANCEL.is_set():
                raise InstallCancelled()
            if ok:
                with DATA_LOCK:
                    ok_ip, ip_info = assign_static_ip(int(ctid), containers)
                    log_network(app, int(ctid), ok_ip, ip_info)
                    containers["samba"] = resolve_entry("samba", int(ctid))
                    save_json(CONTAINERS_FILE, containers)
                    reserved_ips.discard(net_alloc["ip"])
                    smb_url = containers["samba"].get("smb")
                    samba_ip = containers["samba"].get("ip") or ""
                ok_m, msg_m = ensure_host_smb_mount(samba_ip, samba_password())
                if not ok_m:
                    log_engine_note("samba", msg_m)
                bump("ok")
                update(app, status="ok", ip=samba_ip,
                       port=service_port("samba",
                                         containers.get("samba") or {}),
                       message=f"общая папка SMB: {smb_url}; {msg_m}",
                       progress=100, phase="")
            else:
                if not existed_before:
                    ok_clean, clean_msg = cleanup_failed_ct(ctid,
                                                             net_alloc["ip"])
                    if clean_msg:
                        message += "; " + clean_msg
                    if not ok_clean:
                        log_engine_note("samba", clean_msg)
                with DATA_LOCK:
                    reserved_ips.discard(net_alloc["ip"])
                bump("failed")
                update(app, status="failed", message=message, progress=100,
                       phase="")
            set_current(app, False)
            return

        if app not in {entry["id"] for entry in catalog.get("apps", [])}:
            update(app, status="failed", message="нет в каталоге (проверьте слаг)")
            bump("failed")
            return

        precheck = app_precheck(app)
        if precheck:
            update(app, status="failed", message=precheck, progress=100,
                   phase="")
            bump("failed")
            return

        if is_vm:
            vmid = existing.get("vmid")
            if vmid and qm_status(int(vmid)) is not None:
                entry = resolve_vm_entry(app, int(vmid))
                with DATA_LOCK:
                    containers[app] = entry
                    save_json(CONTAINERS_FILE, containers)
                update(app, status="skipped", vmid=int(vmid),
                       ip=entry.get("ip"),
                       port=service_port(app, entry),
                       message=f"уже установлен (VM {vmid})")
                bump("skipped")
                return
            required_arch = VM_REQUIRED_ARCH.get(app)
            if required_arch and host_arch() != required_arch:
                update(app, status="unsupported",
                       message=f"нужна архитектура {required_arch} "
                               f"(хост: {host_arch()})")
                bump("unsupported")
                return
            with DATA_LOCK:
                if not vmid:
                    try:
                        vmid = next_ctid(used_ids(containers, reserved_ctids))
                    except RuntimeError as exc:
                        update(app, status="failed", message=str(exc))
                        bump("failed")
                        return
                    reserved_ctids.add(int(vmid))
                else:
                    vmid = int(vmid)
            set_current(app, True)
            cb = make_progress(app)
            update(app, status="running", vmid=int(vmid),
                   message="создаём VM…", progress=0, phase="подготовка VM")
            ok, message = run_vm_install(app, int(vmid), res, ref,
                                         LOG_DIR / f"{app}.log",
                                         progress_cb=cb)
            if ok and CANCEL.is_set():
                raise InstallCancelled()
            if ok:
                entry = resolve_vm_entry(app, int(vmid))
                with DATA_LOCK:
                    containers[app] = entry
                    save_json(CONTAINERS_FILE, containers)
                bump("ok")
                update(app, status="ok", ip=entry.get("ip"),
                       port=service_port(app, entry), message=message,
                       progress=100, phase="")
            else:
                ok_clean, clean_msg = cleanup_failed_vm(int(vmid))
                if clean_msg:
                    message += "; " + clean_msg
                if not ok_clean:
                    log_engine_note(app, clean_msg)
                bump("failed")
                update(app, status="failed", message=message, progress=100,
                       phase="")
            set_current(app, False)
            return

        if ctid and pct_status(int(ctid)) is not None:
            with DATA_LOCK:
                ok_ip, ip_info = assign_static_ip(int(ctid), containers)
                log_network(app, int(ctid), ok_ip, ip_info)
                entry = resolve_entry(app, int(ctid))
                containers[app] = entry
                save_json(CONTAINERS_FILE, containers)
            if app in SHARE_APPS:
                mount_share(int(ctid))
                if app == "qbittorrent":
                    configure_qbittorrent(int(ctid))
            extra_msg = ""
            if app == "alpine-nextcloud":
                app_ip = (containers.get(app) or {}).get("ip") or ""
                ok_nc, msg_nc = configure_alpine_nextcloud(int(ctid), app_ip)
                if not ok_nc:
                    log_engine_note(app, msg_nc)
                extra_msg += "; " + msg_nc
            if app == "nextexplorer":
                mount_credentials_dir(int(ctid))
                ok_ne, msg_ne = ensure_nextexplorer_local_folder(int(ctid))
                if ok_ne:
                    extra_msg = "; " + msg_ne
                else:
                    log_engine_note("nextexplorer", msg_ne)
                    extra_msg = "; " + msg_ne
            if app == "dockge":
                ok_st, msg_st = ensure_dockge_stacks(int(ctid), host)
                if not ok_st:
                    update(app, status="failed", message=msg_st, progress=100,
                           phase="")
                    bump("failed")
                    return
                extra_msg = "; " + msg_st
            update(app, status="skipped", ctid=int(ctid),
                   ip=entry.get("ip"),
                   port=service_port(app, entry),
                   message=f"уже установлен (CT {ctid}){extra_msg}")
            bump("skipped")
            return

        install_url = f"{RAW_BASE}/{ref}/install/{app}-install.sh"
        try:
            install_exists = http_probe(install_url)
            addon = not install_exists and is_addon(app, ref)
        except ProbeError as exc:
            update(app, status="failed",
                   message=f"сеть: не удалось проверить наличие скрипта ({exc})",
                   progress=100, phase="")
            bump("failed")
            return
        if not install_exists and not addon:
            update(app, status="unsupported",
                   message="нет ни install-, ни addon-скрипта в каталоге")
            bump("unsupported")
            return

        with DATA_LOCK:
            if not ctid:
                try:
                    ctid = next_ctid(used_ids(containers, reserved_ctids))
                except RuntimeError as exc:
                    update(app, status="failed", message=str(exc))
                    bump("failed")
                    return
                reserved_ctids.add(int(ctid))
            try:
                net_alloc = reserve_static_ip(int(ctid), containers, reserved_ips)
            except RuntimeError as exc:
                update(app, status="failed", message=str(exc),
                       progress=100, phase="")
                bump("failed")
                return

        set_current(app, True)
        cb = make_progress(app)
        if addon:
            cb(10, "создание базового контейнера")
            update(app, status="running", ctid=ctid, ip=net_alloc["ip"],
                   message="создаём базовый контейнер…", progress=10,
                   phase="создание базового контейнера")
            ok, message = run_base_container(app, ctid, res, ref,
                                             LOG_DIR / f"{app}.log",
                                             net_alloc=net_alloc)
            if ok:
                update(app, message="устанавливаем addon…", phase="установка addon")
                ok, message = run_addon(app, ctid, ref, LOG_DIR / f"{app}.log",
                                        progress_cb=cb)
        else:
            update(app, status="running", ctid=ctid, ip=net_alloc["ip"],
                   message="создаём контейнер…", progress=0, phase="подготовка")
            attempt = 1
            while True:
                ok, message = run_install(app, ctid, res, ref,
                                          LOG_DIR / f"{app}.log",
                                          progress_cb=cb, net_alloc=net_alloc)
                if ok or attempt >= INSTALL_RETRY_ATTEMPTS or CANCEL.is_set():
                    break
                try:
                    log_tail = (LOG_DIR / f"{app}.log").read_text(
                        errors="replace")[-12000:]
                except OSError:
                    log_tail = ""
                if not transient_failure(log_tail + "\n" + message):
                    break
                log_engine_note(
                    app,
                    f"сетевая ошибка установки (попытка {attempt}/"
                    f"{INSTALL_RETRY_ATTEMPTS}), повтор через "
                    f"{INSTALL_RETRY_DELAY} с: {message[:200]}")
                cleaned, clean_msg = cleanup_failed_ct(ctid, net_alloc["ip"])
                if not cleaned:
                    message += "; " + clean_msg
                    break
                attempt += 1
                update(app, status="running", ctid=ctid, ip=net_alloc["ip"],
                       message="повтор установки после сетевой ошибки "
                               f"({attempt}/{INSTALL_RETRY_ATTEMPTS})…",
                       progress=5, phase="повтор установки")
                time.sleep(INSTALL_RETRY_DELAY)
                if CANCEL.is_set():
                    raise InstallCancelled()
        if ok and app == "dockge":
            ok_st, msg_st = ensure_dockge_stacks(ctid, host)
            if not ok_st:
                ok, message = False, ("Dockge установлен, но compose-шаблоны "
                                      "не созданы: " + msg_st)
            else:
                message += f"; {msg_st}"
        if ok and CANCEL.is_set():
            raise InstallCancelled()
        if ok:
            with DATA_LOCK:
                ok_ip, ip_info = assign_static_ip(ctid, containers)
                log_network(app, ctid, ok_ip, ip_info)
                entry = resolve_entry(app, ctid)
                containers[app] = entry
                save_json(CONTAINERS_FILE, containers)
                reserved_ips.discard(net_alloc["ip"])
            if app in SHARE_APPS:
                mount_share(ctid)
                if app == "qbittorrent":
                    configure_qbittorrent(ctid)
            if app == "nextexplorer":
                mount_credentials_dir(ctid)
                ok_ne, msg_ne = ensure_nextexplorer_local_folder(ctid)
                if not ok_ne:
                    log_engine_note("nextexplorer", msg_ne)
                message += "; " + msg_ne
            if app == "alpine-nextcloud":
                app_ip = (containers.get(app) or {}).get("ip") or ""
                ok_nc, msg_nc = configure_alpine_nextcloud(ctid, app_ip)
                if not ok_nc:
                    log_engine_note(app, msg_nc)
                message += "; " + msg_nc
            bump("ok")
            update(app, status="ok", ip=entry.get("ip"),
                   port=service_port(app, entry), message=message,
                   progress=100, phase="")
        else:
            ok_clean, clean_msg = cleanup_failed_ct(ctid, net_alloc["ip"])
            if clean_msg:
                message += "; " + clean_msg
            if not ok_clean:
                log_engine_note(app, clean_msg)
            with DATA_LOCK:
                reserved_ips.discard(net_alloc["ip"])
            bump("failed")
            update(app, status="failed", message=message, progress=100, phase="")
        set_current(app, False)

    def finish_aborted(app: str, cancelled: bool, error: str = "") -> None:
        clean_note = ""
        try:
            with DATA_LOCK:
                known = app in containers
            with STATE_LOCK:
                item = next((a for a in state.get("apps", [])
                             if a.get("id") == app), {})
            if not known:
                ctid_bad = item.get("ctid")
                ip_bad = item.get("ip")
                if ctid_bad:
                    # cleanup_failed_ct также убирает orphan-LV и ARP-запись.
                    _, clean_msg = cleanup_failed_ct(int(ctid_bad), ip_bad)
                    if clean_msg:
                        clean_note = "; " + clean_msg
                if ip_bad:
                    with DATA_LOCK:
                        reserved_ips.discard(ip_bad)
                    clear_neighbor(ip_bad)
                vmid_bad = item.get("vmid")
                if vmid_bad and qm_status(int(vmid_bad)) is not None:
                    _, clean_msg = cleanup_failed_vm(int(vmid_bad))
                    if clean_msg:
                        clean_note = "; " + clean_msg
        except Exception:
            pass
        if cancelled:
            bump("cancelled")
            update(app, status="cancelled",
                   message=("отменено пользователем" + clean_note),
                   progress=100, phase="")
            set_current(app, False)
        else:
            bump("failed")
            update(app, status="failed",
                   message=(f"внутренняя ошибка: {error}"[:120] + clean_note),
                   progress=100, phase="")

    def run_app(app: str) -> None:
        if CANCEL.is_set():
            bump("cancelled")
            update(app, status="cancelled",
                   message="отменено пользователем", progress=100, phase="")
            return
        try:
            process_app(app)
        except InstallCancelled:
            finish_aborted(app, cancelled=True)
        except Exception as exc:  # поток не должен ронять движок
            if CANCEL.is_set():
                finish_aborted(app, cancelled=True)
            else:
                try:
                    LOG_DIR.mkdir(parents=True, exist_ok=True)
                    with (LOG_DIR / "engine-errors.log").open("a", encoding="utf-8") as log:
                        log.write(f"{now()} {app}: {exc!r}\n")
                except OSError:
                    pass
                finish_aborted(app, cancelled=False, error=str(exc))

    from concurrent.futures import ThreadPoolExecutor
    non_dashboard = [app for app in apps if app not in DASHBOARD_APPS]
    dashboard_apps = [app for app in apps if app in DASHBOARD_APPS]
    if parallel > 1 and len(non_dashboard) > 1:
        with ThreadPoolExecutor(max_workers=parallel) as pool:
            futures = [pool.submit(run_app, app) for app in non_dashboard]
            for future in futures:
                future.result()
    else:
        for app in non_dashboard:
            run_app(app)
    for app in dashboard_apps:
        run_app(app)

    if not CANCEL.is_set():
        ok_oo, msg_oo = configure_onlyoffice_integration(containers)
        if msg_oo:
            log_engine_note("onlyoffice", msg_oo)

    if not CANCEL.is_set():
        kuma = containers.get("uptimekuma") or {}
        if kuma.get("ctid") and pct_status(int(kuma["ctid"])) is not None:
            ok_kuma, kuma_message = configure_uptimekuma(
                int(kuma["ctid"]), containers, host, catalog)
            if not ok_kuma:
                try:
                    with (LOG_DIR / "uptimekuma-monitors.log").open("a", encoding="utf-8") as log:
                        log.write(f"{now()} {kuma_message}\n")
                except OSError:
                    pass

    if not CANCEL.is_set():
        ne_info = containers.get("nextexplorer") or {}
        if ne_info.get("ctid") and pct_status(int(ne_info["ctid"])) is not None:
            mount_credentials_dir(int(ne_info["ctid"]))
        cred_entries = provision_credentials(containers, catalog)
        state["credentials"] = cred_entries

    if not CANCEL.is_set():
        dashy = containers.get("dashy") or {}
        if dashy.get("ctid") and pct_status(int(dashy["ctid"])) is not None:
            sync_containers(containers, catalog)
            message = configure_dashy(int(dashy["ctid"]), containers, host, catalog)
            update("dashy", message=((dashy.get("message") or "") + "; " + message).strip("; "))
    state["links"] = {
        "dashboard": ((containers.get("dashy") or {}).get("url")
                      if "dashy" in apps else None),
        "proxmox": f"https://{host}:8006" if host else None,
    }
    cancelled_run = CANCEL.is_set()
    with STATE_LOCK:
        recalc_locked()
        if cancelled_run:
            state["cancelled"] = True
            for item in state["apps"]:
                if item.get("status") == "queued":
                    item["status"] = "cancelled"
                    item["message"] = "отменено пользователем"
                    item["progress"] = 100
                    state["summary"]["cancelled"] += 1
            recalc_locked()
        state["progress"] = 100
        state["eta_seconds"] = 0
        state["running"] = False
        state["finished_at"] = now()
        write_state(state)
    print(json.dumps(state["summary"], ensure_ascii=False))
    if cancelled_run:
        return 130
    return 0 if state["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

