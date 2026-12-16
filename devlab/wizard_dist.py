"""Подготовка файлов wizard/движка для публикации на GitHub.

Хук в ISO и dist-каталог для GitHub должны содержать уже готовый движок:
плейсхолдер @KUMA_MONITORS_JS@ подставляется на этапе сборки/рендера.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE_PATH = ROOT / "devlab/firstboot/install-engine.py"
TUI_PATH = ROOT / "devlab/firstboot/wizard-tui.py"
KUMA_JS_PATH = ROOT / "devlab/firstboot/uptime-kuma-monitors.js"
PICKER_PATH = ROOT / "devlab/firstboot/disk-picker.sh"
PRESETS_PATH = ROOT / "catalog/presets.toml"
CATALOG_SNAPSHOT = ROOT / "catalog/snapshot/catalog.json"
FEATURED_PRESET_ID = "samohosting-home"
# Должен совпадать с AUTO_DISK_RESERVE_GB в wizard-tui.py.
AUTO_DISK_RESERVE_GB = 32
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


def recommended_disk_required_gb() -> int:
    """Минимальный системный диск для рекомендуемого набора (как в TUI)."""
    data = tomllib.loads(PRESETS_PATH.read_text())
    presets = data.get("preset", [])
    preset = next((p for p in presets if p.get("id") == FEATURED_PRESET_ID),
                  presets[0] if presets else None)
    if not preset:
        raise ValueError("presets.toml: нет рекомендуемого пресета")
    catalog = json.loads(CATALOG_SNAPSHOT.read_text())
    apps = {app["id"]: app for app in catalog.get("apps", [])}
    need = 0
    for app_id in preset.get("apps", []):
        app = apps.get(app_id)
        if not app:
            raise ValueError(f"пресет {preset.get('id')}: нет приложения {app_id}")
        need += int((app.get("resources") or {}).get("disk_gb") or 0)
    return need + AUTO_DISK_RESERVE_GB


def render_disk_picker() -> str:
    """Вернуть disk-picker.sh с подставленным порогом размера диска."""
    value = recommended_disk_required_gb()
    text = PICKER_PATH.read_text()
    if "@RECOMMENDED_DISK_GB@" not in text:
        raise ValueError("disk-picker.sh: нет плейсхолдера @RECOMMENDED_DISK_GB@")
    text = text.replace("@RECOMMENDED_DISK_GB@", str(value))
    if "@RECOMMENDED_DISK_GB@" in text:
        raise ValueError("disk-picker.sh: не раскрыт @RECOMMENDED_DISK_GB@")
    return text
