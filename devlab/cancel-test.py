#!/usr/bin/env python3
"""Проверка ручной отмены установки из Wizard (режим D) и движка.

Запуск:
    python3 devlab/cancel-test.py
"""
from __future__ import annotations

import importlib.util
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeScreen:
    def __init__(self, h=25, w=80):
        self.h, self.w = h, w
        self.lines: list[str] = []

    def erase(self):
        self.lines = []

    def getmaxyx(self):
        return self.h, self.w

    def addnstr(self, y, x, text, n, attr=0):
        while len(self.lines) <= y:
            self.lines.append("")
        self.lines[y] += text[:n]

    def refresh(self):
        pass


def test_engine_cancel() -> None:
    engine = load_module("engine_cancel_test",
                         ROOT / "devlab/firstboot/install-engine.py")
    with tempfile.TemporaryDirectory(prefix="cancel-test-") as tmp:
        engine.CANCEL_FILE = Path(tmp) / "cancel.request"
        engine.CANCEL.clear()
        stop = threading.Event()
        watcher = threading.Thread(target=engine.cancel_watcher,
                                   args=(stop,), daemon=True)
        watcher.start()

        def request_later():
            time.sleep(0.5)
            engine.CANCEL_FILE.write_text("cancel\n", encoding="utf-8")

        requester = threading.Thread(target=request_later, daemon=True)
        requester.start()
        started = time.time()
        try:
            engine.run_cancelable(["bash", "-c", "sleep 20"], timeout=30)
            raise AssertionError("run_cancelable не прервался")
        except engine.InstallCancelled:
            elapsed = time.time() - started
            assert elapsed < 5.0, elapsed
        finally:
            stop.set()
            watcher.join(timeout=2)
            requester.join(timeout=2)
        assert engine.CANCEL.is_set()
    print("cancel engine: ok")


def test_tui_button() -> None:
    tui = load_module("tui_cancel_test",
                      ROOT / "devlab/firstboot/wizard-tui.py")
    with tempfile.TemporaryDirectory(prefix="cancel-tui-") as tmp:
        tui.CANCEL_FILE = str(Path(tmp) / "cancel.request")
        assert tui.request_install_cancel() is True
        assert Path(tui.CANCEL_FILE).is_file()
        assert Path(tui.CANCEL_FILE).read_text().strip()

    # Без curses-инициализации подменяем цветовые атрибуты.
    for name in ("a_accent", "a_white", "a_gray", "a_selected",
                 "a_online", "a_error", "a_warn"):
        setattr(tui, name, lambda: 0)
    catalog = {"apps": [{"id": "foo", "name": "Foo"}], "groups": []}
    preset = {"name": "test", "apps": ["foo"]}
    state = {"running": True, "apps": [
        {"id": "foo", "status": "running", "progress": 42, "message": ""}]}
    scr = FakeScreen()
    tui.draw_install_debug(scr, preset, catalog, state, 0)
    text = "\n".join(scr.lines)
    assert "Отменить установку" in text
    assert "C — прервать" in text
    assert "42%" in text
    scr = FakeScreen()
    tui.draw_install_debug(scr, preset, catalog, state, 0,
                           cancel_pending=True)
    assert "Отмена установки" in "\n".join(scr.lines)
    done = {
        "name": "test", "running": False, "progress": 100,
        "started_at": "2026-12-20T10:00:00+00:00",
        "finished_at": "2026-12-20T10:01:00+00:00",
        "summary": {"ok": 1, "failed": 0, "skipped": 0, "cancelled": 0,
                    "unsupported": 0},
        "apps": [{"id": "foo", "status": "ok", "message": "",
                  "ip": "192.168.1.201", "port": 3001}],
        "links": {}, "credentials": [{"app": "foo"}],
    }
    scr = FakeScreen()
    tui.draw_install(scr, preset, catalog, {}, done)
    text = "\n".join(scr.lines)
    assert "192.168.1.201:3001" in text, text
    assert "Пароли, IP-адреса и порты" in text, text
    print("cancel tui: ok")


if __name__ == "__main__":
    test_engine_cancel()
    test_tui_button()
