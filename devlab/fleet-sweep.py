#!/usr/bin/env python3
"""Оркестратор полного E2E-прогона каталога на нескольких VM-воркерах.

VM 900 (лабораторная) берёт тяжёлые CT и VM-приложения, временные воркеры
(строки devlab/out/fleet-workers.tsv) — остальные CT. Каждый воркер получает
батчи из общей очереди; результаты дописываются в сырые JSONL, а мастер
собирает единый full-app-sweep.jsonl и периодически пишет state.json.

Запуск:
    python3 devlab/fleet-sweep.py [--only a,b] [--workers w910,w911,vm900]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog/snapshot/catalog.json"
SWEEP_PY = ROOT / "devlab/app-sweep.py"
REPORT_PY = ROOT / "devlab/fleet-report.py"
KEY = str(ROOT / "devlab/keys/devlab_ed25519")
OUT_BASE = ROOT / "devlab/out"
LAB_IP_FILE = OUT_BASE / "lab-ip"
WORKERS_TSV = OUT_BASE / "fleet-workers.tsv"
FULL_DIR = OUT_BASE / "full-sweep"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_catalog() -> list[dict]:
    return json.loads(CATALOG.read_text(encoding="utf-8")).get("apps", [])


def load_worker_configs(names: list[str] | None) -> list[dict]:
    workers: list[dict] = []
    if LAB_IP_FILE.exists():
        lab_ip = LAB_IP_FILE.read_text(encoding="utf-8").strip()
    else:
        lab_ip = ""
    workers.append({
        "name": "vm900",
        "vmid": "900",
        "ip": lab_ip or "192.168.1.180",
        "role": "heavy",
        "parallel": 4,
        "batch_size": 4,
        "install_timeout": 1200,
    })
    if WORKERS_TSV.exists():
        for line in WORKERS_TSV.read_text(encoding="utf-8").splitlines():
            parts = line.split("\t")
            if len(parts) < 4 or not parts[0].strip():
                continue
            vmid, ip, _mac, _pool = (p.strip() for p in parts[:4])
            if vmid == "900":
                continue
            workers.append({
                "name": f"w{vmid}",
                "vmid": vmid,
                "ip": ip,
                "role": "normal",
                "parallel": 2,
                "batch_size": 4,
                "install_timeout": 1200,
            })
    if names:
        by_name = {w["name"]: w for w in workers}
        missing = [n for n in names if n not in by_name]
        if missing:
            raise SystemExit(f"нет воркеров: {', '.join(missing)}")
        workers = [by_name[n] for n in names]
    return workers


def read_jsonl(path: Path) -> list[dict]:
    out: list[dict] = []
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def enrich(rec: dict, meta: dict, worker: str | None = None) -> dict:
    rec = dict(rec)
    rec["app"] = meta["id"]
    rec["name"] = meta.get("name")
    rec["group"] = meta.get("group")
    rec["type"] = meta.get("type")
    rec["os"] = meta.get("os") or "debian"
    rec["os_version"] = meta.get("os_version") or "13"
    if worker:
        rec["worker"] = worker
    rec["ok"] = bool(rec.get("ok"))
    return rec


class Master:
    def __init__(self, args):
        self.args = args
        self.out_dir = Path(args.out_dir)
        self.raw_dir = self.out_dir / "raw"
        self.logs_dir = self.out_dir / "logs"
        for p in (self.out_dir, self.raw_dir, self.logs_dir):
            p.mkdir(parents=True, exist_ok=True)
        self.combined = self.out_dir / "full-app-sweep.jsonl"
        self.state_file = self.out_dir / "state.json"
        self.log_file = self.out_dir / "master.log"
        self.catalog_list = load_catalog()
        self.catalog = {a["id"]: a for a in self.catalog_list}
        self.workers = load_worker_configs(
            [x.strip() for x in args.workers.split(",") if x.strip()]
            if args.workers else None)
        for w in self.workers:
            w["seq"] = 0
            w["deployed"] = False
            w["active"] = []
            w["batches"] = 0
            w["ok"] = 0
            w["failed"] = 0
            w["done"] = 0
            w["since"] = None
        self.lock = threading.RLock()
        self.qlock = threading.Lock()
        self.stop = threading.Event()
        self.started = time.time()
        self.run_apps_done = 0
        self.last_state_write = 0.0

        self.records: dict[str, dict] = {}
        for rec in read_jsonl(self.combined):
            app = rec.get("app")
            if app in self.catalog:
                self.records[app] = enrich(rec, self.catalog[app], rec.get("worker"))
        # Сырые результаты дополняют combined только если они не старее.
        # Иначе после рестарта старый failed из raw мог перетереть свежий ok,
        # полученный при повторе на другом воркере.
        for raw in sorted(self.raw_dir.glob("*.jsonl")):
            wname = raw.stem
            for rec in read_jsonl(raw):
                app = rec.get("app")
                if app not in self.catalog:
                    continue
                prev = self.records.get(app)
                if prev is not None and (rec.get("time") or "") < (prev.get("time") or ""):
                    continue
                self.records[app] = enrich(rec, self.catalog[app],
                                           rec.get("worker") or wname)

        only_raw = args.only
        if getattr(args, "only_file", ""):
            only_raw = Path(args.only_file).read_text(encoding="utf-8")
            only_raw = ",".join(x.strip() for x in only_raw.splitlines() if x.strip())
        only = [x.strip() for x in only_raw.split(",") if x.strip()] if only_raw else []
        if only:
            unknown = [a for a in only if a not in self.catalog]
            if unknown:
                raise SystemExit(f"нет в каталоге: {', '.join(unknown)}")
            selected = only
        else:
            selected = []
            for meta in self.catalog_list:
                app = meta["id"]
                if app == "samba":
                    continue
                if app in self.records and not (args.retry_failed and not self.records[app].get("ok")):
                    continue
                selected.append(app)

        rnd = random.Random(20261218)
        rnd.shuffle(selected)
        self.vm_queue = [a for a in selected if self.catalog[a].get("type") == "vm"]
        self.heavy_queue = []
        self.normal_queue = []
        for app in selected:
            if app == "samba":
                continue
            meta = self.catalog[app]
            if meta.get("type") == "vm":
                continue
            res = meta.get("resources") or {}
            if int(res.get("ram_mb") or 0) >= 6144 or int(res.get("disk_gb") or 0) >= 30:
                self.heavy_queue.append(app)
            else:
                self.normal_queue.append(app)
        self.total_selected = len(selected)
        self.queue_total = len(selected)
        self.initial_records = len(self.records)
        self.write_combined()
        self.write_state()

    def log(self, msg: str) -> None:
        line = f"{now()} {msg}"
        with self.lock:
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        print(line, flush=True)

    def claim_batch(self, worker: dict) -> list[str]:
        with self.qlock:
            if worker["role"] == "heavy":
                if self.heavy_queue:
                    batch = [self.heavy_queue.pop(0)]
                    while (len(batch) < worker["batch_size"]
                           and self.heavy_queue):
                        batch.append(self.heavy_queue.pop(0))
                    return batch
                if self.vm_queue:
                    return [self.vm_queue.pop(0)]
            batch = []
            while self.normal_queue and len(batch) < worker["batch_size"]:
                batch.append(self.normal_queue.pop(0))
            return batch

    def remaining_queue(self) -> int:
        with self.qlock:
            return len(self.normal_queue) + len(self.heavy_queue) + len(self.vm_queue)

    def write_combined(self) -> None:
        with self.lock:
            ordered = [self.records[a] for a in self.catalog if a in self.records]
            tmp = self.combined.with_suffix(".jsonl.tmp")
            tmp.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ordered),
                encoding="utf-8")
            os.replace(tmp, self.combined)

    def write_state(self) -> None:
        with self.lock:
            recs = list(self.records.values())
            ok = sum(1 for r in recs if r.get("ok"))
            failed = sum(1 for r in recs if not r.get("ok"))
            pending = len(self.catalog) - len(recs)
            elapsed = time.time() - self.started
            remaining = self.remaining_queue()
            eta = (int(elapsed / self.run_apps_done * remaining)
                   if self.run_apps_done > 0 and remaining > 0 else 0)
            state = {
                "time": now(),
                "started_at": datetime.fromtimestamp(self.started, timezone.utc).isoformat(timespec="seconds"),
                "elapsed_seconds": int(elapsed),
                "catalog_total": len(self.catalog),
                "processed": len(recs),
                "ok": ok,
                "failed": failed,
                "pending": pending,
                "queue_remaining": remaining,
                "run_apps_done": self.run_apps_done,
                "eta_seconds": eta,
                "workers": {
                    w["name"]: {
                        "ip": w["ip"],
                        "vmid": w["vmid"],
                        "role": w["role"],
                        "active": w["active"],
                        "batches": w["batches"],
                        "done": w["done"],
                        "ok": w["ok"],
                        "failed": w["failed"],
                        "since": w["since"],
                    }
                    for w in self.workers
                },
            }
            tmp = self.state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.state_file)
            self.last_state_write = time.time()

    def record_batch(self, worker: dict, batch: list[str], tag: str,
                     before_size: int, rc: int) -> None:
        raw_file = self.raw_dir / f"{worker['name']}.jsonl"
        new_recs: dict[str, dict] = {}
        if raw_file.exists():
            data = raw_file.read_bytes()[before_size:]
            for line in data.decode("utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                app = rec.get("app")
                if app in batch:
                    new_recs[app] = rec
        with self.lock:
            for app in batch:
                meta = self.catalog[app]
                rec = new_recs.get(app)
                if rec is None:
                    rec = {
                        "time": now(),
                        "app": app,
                        "status": "error",
                        "ok": False,
                        "ctid": None,
                        "vmid": None,
                        "actual": "",
                        "url": "",
                        "http_code": "",
                        "message": f"оркестратор: батч {tag} не записал результат (rc={rc})",
                        "batch_rc": rc,
                        "log_tail": "",
                    }
                rec = enrich(rec, meta, worker["name"])
                self.records[app] = rec
                if rec.get("ok"):
                    worker["ok"] += 1
                else:
                    worker["failed"] += 1
            worker["done"] += len(batch)
            self.run_apps_done += len(batch)
            self.write_combined()
            self.write_state()

    def run_batch(self, worker: dict, batch: list[str]) -> None:
        worker["seq"] += 1
        seq = worker["seq"]
        tag = f"{worker['name']}-b{seq:04d}"
        raw_file = self.raw_dir / f"{worker['name']}.jsonl"
        raw_file.parent.mkdir(parents=True, exist_ok=True)
        batch_log = self.logs_dir / f"{tag}.remote.log"
        runner_log = self.logs_dir / f"{tag}.log"
        any_vm = any(self.catalog[a].get("type") == "vm" for a in batch)
        eff_par = 1 if any_vm else max(1, worker["parallel"])
        per_app = worker["install_timeout"]
        waves = (len(batch) + eff_par - 1) // eff_par
        outer = waves * per_app + 300
        before_size = raw_file.stat().st_size if raw_file.exists() else 0
        cmd = [
            sys.executable, str(SWEEP_PY),
            "--ip", worker["ip"], "--key", KEY, "--vmid", worker["vmid"],
            "--out", str(self.raw_dir), "--out-file", str(raw_file),
            "--apps", ",".join(batch),
            "--batch-size", str(len(batch)),
            "--timeout", str(outer),
            "--install-timeout", str(per_app),
            "--parallel", str(worker["parallel"]),
            "--batch-log", str(batch_log),
            "--no-final-sync",
        ]
        if not worker["deployed"] and not self.args.no_deploy:
            cmd.append("--deploy")
        with self.lock:
            worker["active"] = batch
            worker["batches"] += 1
            worker["since"] = now()
        self.log(f"[{tag}] start {worker['ip']} apps={','.join(batch)} "
                 f"par={eff_par} outer={outer}s")
        t0 = time.time()
        rc = -999
        stdout = stderr = ""
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                                  text=True, timeout=outer + 600)
            rc = proc.returncode
            stdout, stderr = proc.stdout, proc.stderr
        except subprocess.TimeoutExpired as exc:
            rc = -9
            stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            self.log(f"[{tag}] таймаут оркестратора {outer + 600}s")
        except Exception as exc:  # noqa: BLE001
            self.log(f"[{tag}] ошибка запуска: {exc!r}")
        elapsed = time.time() - t0
        runner_log.write_text(
            f"$ {' '.join(shlex.quote(x) for x in cmd)}\n"
            f"--- rc={rc} elapsed={elapsed:.1f}s ---\n"
            f"{stdout}\n{stderr}\n", encoding="utf-8")
        worker["deployed"] = True
        self.record_batch(worker, batch, tag, before_size, rc)
        new_ok = sum(1 for a in batch if self.records.get(a, {}).get("ok"))
        self.log(f"[{tag}] done rc={rc} {elapsed:.0f}s ok={new_ok}/{len(batch)}")
        with self.lock:
            worker["active"] = []
            worker["since"] = None
            self.write_state()

    def worker_loop(self, worker: dict) -> None:
        try:
            while not self.stop.is_set():
                batch = self.claim_batch(worker)
                if not batch:
                    break
                self.run_batch(worker, batch)
                with self.lock:
                    total_batches = sum(w["batches"] for w in self.workers)
                if self.args.max_batches and total_batches >= self.args.max_batches:
                    self.stop.set()
                    break
        except Exception as exc:  # noqa: BLE001
            self.log(f"[{worker['name']}] поток упал: {exc!r}")

    def run(self) -> int:
        self.log(f"старт: приложений в очереди={self.total_selected} "
                 f"(already={self.initial_records}) "
                 f"воркеры={','.join(w['name'] for w in self.workers)}")
        if self.args.dry_run:
            print(json.dumps({
                "selected": self.total_selected,
                "normal": len(self.normal_queue),
                "heavy": len(self.heavy_queue),
                "vm": len(self.vm_queue),
                "workers": [w["name"] for w in self.workers],
            }, ensure_ascii=False))
            return 0
        threads = [threading.Thread(target=self.worker_loop, args=(w,), daemon=False)
                   for w in self.workers]
        for t in threads:
            t.start()
        try:
            while any(t.is_alive() for t in threads):
                for t in threads:
                    t.join(timeout=5)
                with self.lock:
                    if time.time() - self.last_state_write > 30:
                        self.write_state()
        except KeyboardInterrupt:
            self.log("остановка по Ctrl-C")
            self.stop.set()
            for t in threads:
                t.join(timeout=10)
        self.write_combined()
        self.write_state()
        report = subprocess.run([sys.executable, str(REPORT_PY),
                                 "--out-dir", str(self.out_dir)],
                                capture_output=True, text=True)
        self.log("отчёт:\n" + report.stdout + report.stderr)
        (self.out_dir / "DONE").write_text(now() + "\n", encoding="utf-8")
        return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(FULL_DIR))
    ap.add_argument("--only", default="",
                    help="только эти приложения (через запятую), даже если уже есть результат")
    ap.add_argument("--only-file", default="",
                    help="файл со списком приложений (по одному в строке)")
    ap.add_argument("--retry-failed", action="store_true",
                    help="перепроверить все ранее упавшие приложения")
    ap.add_argument("--workers", default="",
                    help="список имён воркеров через запятую (vm900,w910,w911)")
    ap.add_argument("--max-batches", type=int, default=0)
    ap.add_argument("--no-deploy", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    master = Master(args)
    return master.run()


if __name__ == "__main__":
    sys.exit(main())
