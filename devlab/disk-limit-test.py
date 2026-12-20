#!/usr/bin/env python3
"""Проверка гейта размера диска в TUI (devlab/firstboot/wizard-tui.py).

Запуск:
    python3 devlab/disk-limit-test.py
"""
from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_tui():
    spec = importlib.util.spec_from_file_location(
        "selfhost_wizard_tui", ROOT / "devlab/firstboot/wizard-tui.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def main() -> int:
    tui = load_tui()
    catalog = json.loads((ROOT / "catalog/snapshot/catalog.json").read_text())
    data = tomllib.loads((ROOT / "catalog/presets.toml").read_text())
    featured = next(p for p in data["preset"] if p["id"] == "samohosting-home")
    required = tui.recommended_disk_required_gb(featured, catalog)
    assert required == 114, required

    def facts(disk_gb: int):
        return (8, 16, 12, "local-lvm", 54, 30, disk_gb)

    assert tui.disk_shortage_blocked(featured, catalog, facts(10)) is True
    assert tui.disk_shortage_blocked(featured, catalog, facts(32)) is True
    assert tui.disk_shortage_blocked(featured, catalog, facts(106)) is True
    assert tui.disk_shortage_blocked(featured, catalog, facts(114)) is False
    assert tui.disk_shortage_blocked(featured, catalog, facts(120)) is False
    assert tui.disk_shortage_blocked(featured, catalog, facts(0)) is False
    assert tui.recommended_disk_required_gb(featured, None) == 0
    print(f"disk-limit: ok (нужно {required} GB, 106 блокируется, 114 и 120 проходят)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
