"""Подготовка файлов wizard/движка для публикации на GitHub.

Хук в ISO и dist-каталог для GitHub должны содержать уже готовый движок:
плейсхолдер @KUMA_MONITORS_JS@ подставляется на этапе сборки/рендера.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE_PATH = ROOT / "devlab/firstboot/install-engine.py"
TUI_PATH = ROOT / "devlab/firstboot/wizard-tui.py"
KUMA_JS_PATH = ROOT / "devlab/firstboot/uptime-kuma-monitors.js"


def render_engine() -> str:
    """Вернуть install-engine.py с подставленным JS мониторов Uptime Kuma."""
    text = ENGINE_PATH.read_text()
    if "@KUMA_MONITORS_JS@" in text:
        if not KUMA_JS_PATH.is_file():
            raise FileNotFoundError(f"нет JS мониторов: {KUMA_JS_PATH}")
        text = text.replace(
            "@KUMA_MONITORS_JS@", KUMA_JS_PATH.read_text().strip())
    if "@KUMA_MONITORS_JS@" in text:
        raise ValueError("не удалось подставить @KUMA_MONITORS_JS@")
    return text


def render_tui(presets_url: str) -> str:
    """Вернуть wizard-tui.py с подставленным presets_url по умолчанию."""
    text = TUI_PATH.read_text()
    if "@PRESETS_URL@" in text:
        text = text.replace("@PRESETS_URL@", presets_url)
    if "@PRESETS_URL@" in text:
        raise ValueError("не удалось подставить @PRESETS_URL@")
    return text
