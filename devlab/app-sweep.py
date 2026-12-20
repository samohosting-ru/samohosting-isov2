#!/usr/bin/env python3
"""E2E-прогон приложений через движок на лабораторной VM.

Каждый батч ставится через /opt/samohosting_installer/install.py, результаты
пишутся в JSONL, после батча созданные тестовые CT/VM удаляются (если не --keep).
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog/snapshot/catalog.json"
DIST = ROOT / "dist"

SSH_OPTS = [
    "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR",
    "-o", "ConnectTimeout=8",
]


class Lab:
    def __init__(self, ip: str, key: str):
        self.ip = ip
        self.key = key

    def ssh(self, cmd: str, *, input_text: str | None = None,
            timeout: int = 60) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["ssh", *SSH_OPTS, "-i", self.key, f"root@{self.ip}", cmd],
            input=input_text, text=True, capture_output=True,
            timeout=timeout,
        )

    def get(self, path: str, timeout: int = 30) -> str:
        r = self.ssh(f"cat {shlex.quote(path)}", timeout=timeout)
        return r.stdout if r.returncode == 0 else ""

    def put(self, src: str, dest: str) -> None:
        data = Path(src).read_text(encoding="utf-8")
        r = self.ssh(f"cat > {shlex.quote(dest)}", input_text=data,
                     timeout=120)
        if r.returncode != 0:
            raise RuntimeError(f"не записал {dest}: {r.stderr[-300:]}")


def existing_apps(lab: Lab) -> set[str]:
    raw = lab.get("/var/lib/samohosting_installer/containers.json")
    if not raw.strip():
        return set()
    try:
        return set(json.loads(raw))
    except Exception:
        return set()


def deploy(lab: Lab) -> None:
    lab.put(str(DIST / "install-engine.py"), "/opt/samohosting_installer/install.py")
    lab.put(str(DIST / "install-engine.py"), "/opt/samohosting_installer/install-local.py")
    lab.put(str(DIST / "catalog.json"), "/var/lib/samohosting_installer/catalog.json")
    lab.ssh("chmod 755 /opt/samohosting_installer/install.py "
            "/opt/samohosting_installer/install-local.py", timeout=30)
    print("deploy: engine + catalog обновлены на VM", flush=True)


def select_apps(args, catalog_apps: dict) -> list[str]:
    if args.apps:
        ids = [x.strip() for x in args.apps.split(",") if x.strip()]
    else:
        ids = [
            a["id"] for a in catalog_apps.values()
            if a.get("type") == "ct" and a.get("upstream", "").startswith("ct/")
        ]
        if args.include_vms:
            ids += [
                a["id"] for a in catalog_apps.values()
                if a.get("type") == "vm" and a.get("upstream", "").startswith("vm/")
            ]
        if args.group:
            groups = {x.strip() for x in args.group.split(",") if x.strip()}
            ids = [i for i in ids if catalog_apps[i].get("group") in groups]
        if args.os:
            want = args.os.lower()
            ids = [i for i in ids
                   if f"{catalog_apps[i].get('os', 'debian')}/{catalog_apps[i].get('os_version', '13')}".lower() == want]
    unknown = [i for i in ids if i not in catalog_apps]
    if unknown:
        raise SystemExit(f"нет в каталоге: {', '.join(unknown)}")
    return ids


_INSPECT = r'''
import json, os, subprocess
apps = os.environ["SWEEP_APPS"].split(",")
def sh(cmd, t=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t)
    except Exception:
        return None
try:
    containers = json.load(open("/var/lib/samohosting_installer/containers.json"))
except Exception:
    containers = {}
res = {}
for app in apps:
    c = containers.get(app) or {}
    ctid, vmid = c.get("ctid"), c.get("vmid")
    actual = ""
    if ctid:
        r = sh(["pct", "status", str(ctid)])
        actual = (r.stdout or r.stderr).strip() if r else "error"
    elif vmid:
        r = sh(["qm", "status", str(vmid)])
        actual = (r.stdout or r.stderr).strip() if r else "error"
    url = c.get("url") or ""
    http = ""
    if url and actual and "running" in actual:
        r = sh(["curl", "-k", "-s", "-o", "/dev/null", "-w", "%{http_code}",
                "--max-time", "6", url], t=10)
        http = (r.stdout or "").strip() if r else ""
    res[app] = {"actual": actual, "url": url, "http_code": http,
                "ctid": ctid, "vmid": vmid}
print(json.dumps(res, ensure_ascii=False))
'''

_CLEAN = r'''
import json, os, subprocess
apps = os.environ["SWEEP_CLEAN_APPS"].split(",")
state = {}
try:
    state = json.load(open("/var/lib/samohosting_installer/install-state.json"))
except Exception:
    pass
entries = {a.get("id"): a for a in state.get("apps", [])}
try:
    containers = json.load(open("/var/lib/samohosting_installer/containers.json"))
except Exception:
    containers = {}
removed = []
for app in apps:
    if app not in containers and not entries.get(app):
        continue
    c = containers.get(app) or {}
    st = entries.get(app) or {}
    ctid, vmid = c.get("ctid") or st.get("ctid"), c.get("vmid") or st.get("vmid")
    ip = c.get("ip") or st.get("ip")
    if ctid:
        subprocess.run(["pct", "stop", str(ctid)], capture_output=True, timeout=120)
        subprocess.run(["pct", "destroy", str(ctid), "--force", "1",
                        "--destroy-unreferenced-disks", "1"],
                       capture_output=True, timeout=120)
        removed.append(f"CT {ctid}")
    if ip:
        # Убираем залипшую ARP-запись, иначе ip_is_free внутри воркера
        # посчитает освобождённый статический адрес занятым (STALE lladdr).
        subprocess.run(["ip", "neigh", "del", ip, "dev", "vmbr0"],
                       capture_output=True, timeout=15)
    if vmid:
        subprocess.run(["qm", "stop", str(vmid)], capture_output=True, timeout=120)
        subprocess.run(["qm", "destroy", str(vmid), "--destroy-unreferenced-disks", "1"],
                       capture_output=True, timeout=120)
        removed.append(f"VM {vmid}")
    containers.pop(app, None)
try:
    tmp = "/var/lib/samohosting_installer/containers.json.tmp"
    open(tmp, "w").write(json.dumps(containers, ensure_ascii=False, indent=2))
    os.replace(tmp, "/var/lib/samohosting_installer/containers.json")
except Exception:
    pass
print("removed:", ", ".join(removed) if removed else "—")
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--vmid", default="900")
    ap.add_argument("--out", required=True)
    ap.add_argument("--apps", default="")
    ap.add_argument("--apps-file", default="")
    ap.add_argument("--parallel", type=int, default=0,
                    help="SELFHOST_PARALLEL для движка на воркере")
    ap.add_argument("--install-timeout", type=int, default=0,
                    help="SELFHOST_INSTALL_TIMEOUT (на одно приложение)")
    ap.add_argument("--group", default="")
    ap.add_argument("--os", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--include-vms", action="store_true")
    ap.add_argument("--batch-size", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("--deploy", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--batch-log", default="",
                    help="путь к логу батча (иначе app-sweep-batch-N.log)")
    ap.add_argument("--out-file", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--resume", action="store_true",
                    help="пропустить приложения, уже успешно записанные в results")
    ap.add_argument("--no-final-sync", action="store_true",
                    help="не пересобирать дашборд/credentials после очистки")
    args = ap.parse_args()

    lab = Lab(args.ip, args.key)
    if args.deploy:
        deploy(lab)
    catalog = {a["id"]: a for a in json.loads(CATALOG.read_text())["apps"]}
    if args.apps_file:
        raw = Path(args.apps_file).read_text(encoding="utf-8")
        args.apps = ",".join(x.strip() for x in raw.replace("\n", ",").split(",") if x.strip())
    if not (args.apps or args.all or args.group or args.os):
        ap.error("укажите --apps, --apps-file, --all, --group или --os")
    requested = select_apps(args, catalog)
    have = existing_apps(lab)
    apps = [a for a in requested if a not in have and a != "samba"]
    skipped = [a for a in requested if a in have or a == "samba"]
    if args.limit > 0:
        apps = apps[:args.limit]
    if not apps:
        print("нет приложений для тестирования (все уже установлены или список пуст)")
        return 0
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = Path(args.out_file) if args.out_file else out_dir / "app-sweep-results.jsonl"
    if args.resume and out_file.exists():
        done = set()
        for line in out_file.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("ok"):
                done.add(rec.get("app"))
        before = len(apps)
        apps = [a for a in apps if a not in done]
        if before != len(apps):
            print(f"resume: пропущено уже успешных: {before - len(apps)}")
    if skipped:
        print(f"пропущены уже установленные/локальные: {', '.join(skipped)}")
    print(f"к тестированию: {len(apps)} приложений, батч={args.batch_size}, "
          f"timeout={args.timeout}s, очистка={'нет' if args.keep else 'да'}")

    results = []
    total_ok = 0
    for b_index, start in enumerate(range(0, len(apps), args.batch_size), 1):
        batch = apps[start:start + args.batch_size]
        csv = ",".join(batch)
        batch_log = (Path(args.batch_log) if args.batch_log
                     else out_dir / f"app-sweep-batch-{b_index}.log")
        print(f"\n[{b_index}] {csv} ...", flush=True)
        t0 = time.time()
        env_prefix = ""
        if args.parallel > 0:
            env_prefix += f"SELFHOST_PARALLEL={int(args.parallel)} "
        if args.install_timeout > 0:
            env_prefix += f"SELFHOST_INSTALL_TIMEOUT={int(args.install_timeout)} "
        remote_cmd = (
            f"{env_prefix}timeout -k 15 {args.timeout} python3 "
            "/opt/samohosting_installer/install.py "
            f"--apps {shlex.quote(csv)} --name {shlex.quote('E2E sweep ' + str(b_index))}"
        )
        proc = lab.ssh(remote_cmd, timeout=args.timeout + 120)
        elapsed = round(time.time() - t0, 1)
        batch_log.parent.mkdir(parents=True, exist_ok=True)
        batch_log.write_text(
            f"$ {remote_cmd}\n--- rc={proc.returncode} duration={elapsed}s ---\n"
            f"{proc.stdout}\n{proc.stderr}",
            encoding="utf-8",
        )
        state_raw = lab.get("/var/lib/samohosting_installer/install-state.json")
        try:
            state = json.loads(state_raw)
        except Exception:
            state = {}
        by_id = {a.get("id"): a for a in state.get("apps", [])}
        inspect_raw = lab.ssh(
            f"SWEEP_APPS={shlex.quote(csv)} python3 -", input_text=_INSPECT,
            timeout=90,
        )
        try:
            actual = json.loads(inspect_raw.stdout.strip().splitlines()[-1])
        except Exception:
            actual = {}
        for app in batch:
            meta = catalog[app]
            st = by_id.get(app) or {}
            act = actual.get(app) or {}
            status = st.get("status") or ("timeout" if proc.returncode == 124 else "missing")
            msg = st.get("message") or ""
            ok = status == "ok" and "running" in (act.get("actual") or "")
            if not ok and proc.returncode == 124:
                status = "timeout"
                if not msg:
                    msg = f"таймаут батча ({args.timeout}s)"
            if ok:
                total_ok += 1
            log_tail = ""
            if not ok:
                log_tail = lab.get(f"/var/lib/samohosting_installer/logs/{app}.log")[-1200:]
            rec = {
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "batch": b_index,
                "app": app,
                "name": meta.get("name"),
                "group": meta.get("group"),
                "type": meta.get("type"),
                "os": meta.get("os", "debian"),
                "os_version": meta.get("os_version", "13"),
                "status": status,
                "ok": ok,
                "ctid": st.get("ctid") or act.get("ctid"),
                "vmid": st.get("vmid") or act.get("vmid"),
                "actual": act.get("actual") or "",
                "url": act.get("url") or "",
                "http_code": act.get("http_code") or "",
                "message": msg,
                "batch_rc": proc.returncode,
                "batch_seconds": elapsed,
                "log_tail": log_tail,
            }
            results.append(rec)
            with out_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            mark = "OK" if ok else "FAIL"
            print(f"  [{mark}] {app}: {status} ct/vm={rec['ctid'] or rec['vmid']} "
                  f"http={rec['http_code'] or '-'} {msg[:100]}")
        if not args.keep:
            clean = lab.ssh(
                f"SWEEP_CLEAN_APPS={shlex.quote(csv)} python3 -", input_text=_CLEAN,
                timeout=300,
            )
            print("  cleanup:", clean.stdout.strip().splitlines()[-1]
                  if clean.stdout.strip() else clean.stderr[-200:])

    if not args.keep and not args.no_final_sync:
        left = sorted(existing_apps(lab))
        if left:
            print("\nфинальная синхронизация дашборда/credentials по базовым приложениям...")
            sync_cmd = (
                "timeout 300 python3 /opt/samohosting_installer/install.py "
                f"--apps {shlex.quote(','.join(left))} --name {shlex.quote('E2E cleanup sync')}"
            )
            lab.ssh(sync_cmd, timeout=360)

    print(f"\nИТОГ: ok={total_ok}/{len(results)}; файл: {out_file}")
    for rec in results:
        if not rec["ok"]:
            print(f"  FAIL {rec['app']}: {rec['message'][:180]}")
    return 0 if total_ok == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
