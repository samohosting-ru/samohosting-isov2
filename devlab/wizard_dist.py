"""Подготовка файлов wizard/движка для публикации на GitHub.

Хук в ISO и dist-каталог для GitHub должны содержать уже готовый движок:
плейсхолдер @KUMA_MONITORS_JS@ подставляется на этапе сборки/рендера.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE_PATH = ROOT / "devlab/firstboot/install-engine.py"
TUI_PATH = ROOT / "devlab/firstboot/wizard-tui.py"
KUMA_JS_PATH = ROOT / "devlab/firstboot/uptime-kuma-monitors.js"
CORE_URL_PREFIX = "https://raw.githubusercontent.com/community-scripts/core/"


def core_url() -> str:
    """URL запиненного community-scripts/core из build.toml [catalog].core_ref."""
    cfg = tomllib.load(open(ROOT / "build.toml", "rb"))
    ref = str((cfg.get("catalog") or {}).get("core_ref", "")).strip()
    if not ref:
        raise ValueError("build.toml: пустой [catalog].core_ref")
    return CORE_URL_PREFIX + ref


def render_engine() -> str:
    """Вернуть install-engine.py с JS мониторов Kuma и URL запиненного core."""
    text = ENGINE_PATH.read_text()
    if "@KUMA_MONITORS_JS@" in text:
        if not KUMA_JS_PATH.is_file():
            raise FileNotFoundError(f"нет JS мониторов: {KUMA_JS_PATH}")
        text = text.replace(
            "@KUMA_MONITORS_JS@", KUMA_JS_PATH.read_text().strip())
    if "@KUMA_MONITORS_JS@" in text:
        raise ValueError("не удалось подставить @KUMA_MONITORS_JS@")
    if "@CORE_URL@" in text:
        text = text.replace("@CORE_URL@", core_url())
    if "@CORE_URL@" in text:
        raise ValueError("не удалось подставить @CORE_URL@")
    return text


def render_tui(presets_url: str) -> str:
    """Вернуть wizard-tui.py с подставленным presets_url по умолчанию."""
    text = TUI_PATH.read_text()
    if "@PRESETS_URL@" in text:
        text = text.replace("@PRESETS_URL@", presets_url)
    if "@PRESETS_URL@" in text:
        raise ValueError("не удалось подставить @PRESETS_URL@")
    return text
