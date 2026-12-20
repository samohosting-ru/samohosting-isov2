#!/usr/bin/env python3
"""Сводная таблица полного E2E-прогона каталога приложений.

Читает catalog.json и JSONL с результатами (по строке на приложение; при
нескольких записях для одного app берётся самая свежая), пишет полную таблицу
в TSV и печатает в stdout только статистику и список ошибок.

    python3 devlab/fleet-report.py [--combined PATH] [--out-dir DIR]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "catalog/snapshot/catalog.json"


def read_jsonl(path: Path) -> dict[str, dict]:
    """Последняя запись по каждому app (по порядку файла)."""
    latest: dict[str, dict] = {}
    if not path.exists():
        return latest
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        app = rec.get("app")
        if app:
            latest[app] = rec
    return latest


def cell(value) -> str:
    if value is None:
        return ""
    text = str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")
    return text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default=str(CATALOG))
    ap.add_argument("--out-dir", default=str(ROOT / "devlab/out/full-sweep"))
    ap.add_argument("--combined", default="")
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    combined = Path(args.combined) if args.combined else out_dir / "full-app-sweep.jsonl"
    catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
    apps = catalog.get("apps", [])
    results = read_jsonl(combined)

    tsv_path = out_dir / "full-app-sweep.tsv"
    fail_path = out_dir / "full-app-sweep-failures.tsv"
    out_dir.mkdir(parents=True, exist_ok=True)

    header = [
        "app", "name", "group", "type", "os", "os_version", "result",
        "status", "ctid", "vmid", "url", "http_code", "worker",
        "time", "message",
    ]
    rows: list[list[str]] = []
    ok_count = fail_count = pending = 0
    failures: list[tuple[str, str, str, str]] = []

    for meta in apps:
        app = meta["id"]
        rec = results.get(app) or {}
        if not rec:
            pending += 1
            result = "pending"
            status = ""
            message = "ещё не проверено"
        elif rec.get("ok"):
            ok_count += 1
            result = "ok"
            status = rec.get("status") or ""
            message = rec.get("message") or ""
        else:
            fail_count += 1
            result = "FAIL"
            status = rec.get("status") or ""
            message = rec.get("message") or rec.get("log_tail") or ""
            failures.append((app, result, status, message))
        rows.append([
            app,
            cell(meta.get("name")),
            cell(meta.get("group")),
            cell(meta.get("type")),
            cell(meta.get("os") or "debian"),
            cell(meta.get("os_version") or "13"),
            result,
            cell(status),
            cell(rec.get("ctid")),
            cell(rec.get("vmid")),
            cell(rec.get("url")),
            cell(rec.get("http_code")),
            cell(rec.get("worker") or rec.get("source")),
            cell(rec.get("time")),
            cell(message)[:600],
        ])

    tsv_path.write_text(
        "\t".join(header) + "\n" +
        "\n".join("\t".join(row) for row in rows) + "\n",
        encoding="utf-8",
    )
    fail_path.write_text(
        "\t".join(["app", "result", "status", "message"]) + "\n" +
        "\n".join("\t".join([a, r, cell(s), cell(m)[:1200]])
                  for a, r, s, m in failures) + "\n",
        encoding="utf-8",
    )

    total = len(apps)
    done = total - pending
    print(f"каталог: {total}; проверено: {done}; ok: {ok_count}; "
          f"ошибок: {fail_count}; не проверено: {pending}")
    print(f"таблица: {tsv_path}")
    print(f"ошибки:  {fail_path}")
    if failures:
        print(f"\nОШИБКИ ({len(failures)}):")
        for app, result, status, message in failures:
            one = cell(message)[:220]
            print(f"  {app} [{result}/{status}]: {one}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
