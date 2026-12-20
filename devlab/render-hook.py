#!/usr/bin/env python3
"""Подставить presets_url из build.toml в шаблон firstboot-хука.

Хук вшивается в ISO как один файл, поэтому ссылка на пресеты не может читаться
из build.toml в рантайме. Сборка рендерит копию с подставленным @PRESETS_URL@.

Использование:
    render-hook.py --out devlab/out/install-firstboot.sh
"""
from __future__ import annotations

import argparse
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from wizard_dist import ENGINE_PATH, render_engine  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--build-toml", default=str(ROOT / "build.toml"))
    parser.add_argument("--template", default=str(ROOT / "devlab/firstboot/install-firstboot.sh"))
    parser.add_argument("--engine", default=str(ROOT / "devlab/firstboot/install-engine.py"))
    parser.add_argument("--tui", default=str(ROOT / "devlab/firstboot/wizard-tui.py"))
    parser.add_argument("--launcher", default=str(ROOT / "devlab/firstboot/run-wizard.sh"))
    parser.add_argument("--wizard-cmd", default=str(ROOT / "devlab/firstboot/start-samohosting.sh"))
    parser.add_argument("--remove-samohosting",
                        default=str(ROOT / "devlab/firstboot/remove-samohosting.sh"))
    parser.add_argument("--tui-url", default="")
    parser.add_argument("--engine-url", default="")
    parser.add_argument("--catalog-url", default="")
    parser.add_argument("--catalog", default=str(ROOT / "catalog/snapshot/catalog.json"))
    parser.add_argument("--out", default=str(ROOT / "devlab/out/install-firstboot.sh"))
    args = parser.parse_args()

    with open(args.build_toml, "rb") as fh:
        config = tomllib.load(fh)
    url = (config.get("catalog") or {}).get("presets_url", "").strip()
    if not url.startswith(("http://", "https://")):
        print(f"build.toml: некорректный catalog.presets_url: {url!r}", file=sys.stderr)
        return 1
    ip_base = (config.get("stack") or {}).get("ip_base", "").strip()
    domain = (config.get("identity") or {}).get("domain", "").strip() or "home.arpa"

    wizard = config.get("wizard") or {}
    base = url.rsplit("/", 1)[0]
    tui_url = (args.tui_url or wizard.get("tui_url") or f"{base}/wizard-tui.py").strip()
    engine_url = (args.engine_url or wizard.get("engine_url")
                  or f"{base}/install-engine.py").strip()
    catalog_url = (args.catalog_url or wizard.get("catalog_url")
                   or f"{base}/catalog.json").strip()
    for label, value in (("tui_url", tui_url), ("engine_url", engine_url),
                         ("catalog_url", catalog_url)):
        if not value.startswith(("http://", "https://")):
            print(f"build.toml: некорректный wizard.{label}: {value!r}", file=sys.stderr)
            return 1

    template = Path(args.template).read_text()
    if "@PRESETS_URL@" not in template:
        print("в шаблоне хука нет плейсхолдера @PRESETS_URL@", file=sys.stderr)
        return 1

    launcher_path = Path(args.launcher)
    if "@LAUNCHER_SH@" in template:
        if not launcher_path.is_file():
            print(f"нет файла лаунчера: {launcher_path}", file=sys.stderr)
            return 1
        template = template.replace("@LAUNCHER_SH@", launcher_path.read_text().rstrip("\n"))

    cmd_path = Path(args.wizard_cmd)
    if "@WIZARD_CMD_SH@" in template:
        if not cmd_path.is_file():
            print(f"нет файла команды wizard: {cmd_path}", file=sys.stderr)
            return 1
        template = template.replace("@WIZARD_CMD_SH@", cmd_path.read_text().rstrip("\n"))

    if "@REMOVE_SAMOHOSTING_SH@" in template:
        remove_path = Path(args.remove_samohosting)
        if not remove_path.is_file():
            print(f"нет скрипта удаления: {remove_path}", file=sys.stderr)
            return 1
        template = template.replace(
            "@REMOVE_SAMOHOSTING_SH@", remove_path.read_text().rstrip("\n"))

    tui_path = Path(args.tui)
    if "@WIZARD_TUI_PY@" in template:
        if not tui_path.is_file():
            print(f"нет файла TUI: {tui_path}", file=sys.stderr)
            return 1
        template = template.replace("@WIZARD_TUI_PY@", tui_path.read_text())

    engine_path = Path(args.engine)
    if "@ENGINE_PY@" in template:
        if not engine_path.is_file():
            print(f"нет файла движка: {engine_path}", file=sys.stderr)
            return 1
        # Кастомный --engine всё ещё может содержать плейсхолдер; штатный файл
        # рендерится общим wizard_dist.render_engine().
        if engine_path.resolve() == ENGINE_PATH.resolve():
            engine_text = render_engine()
        else:
            engine_text = engine_path.read_text()
            if "@KUMA_MONITORS_JS@" in engine_text:
                engine_text = render_engine()
        template = template.replace("@ENGINE_PY@", engine_text)

    if "@CATALOG_JSON@" in template:
        catalog_path = Path(args.catalog)
        if not catalog_path.is_file():
            print(f"нет снапшота каталога: {catalog_path}", file=sys.stderr)
            return 1
        template = template.replace("@CATALOG_JSON@", catalog_path.read_text().rstrip("\n"))

    if "@REMOVE_SAMOHOSTING_SH@" in template:
        print("в шаблоне не раскрыт @REMOVE_SAMOHOSTING_SH@", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    rendered = (template.replace("@PRESETS_URL@", url)
                .replace("@WIZARD_TUI_URL@", tui_url)
                .replace("@ENGINE_URL@", engine_url)
                .replace("@CATALOG_URL@", catalog_url))
    if "@IP_BASE@" in rendered:
        if not ip_base:
            print("build.toml: пустой [stack].ip_base", file=sys.stderr)
            return 1
        rendered = rendered.replace("@IP_BASE@", ip_base)
    rendered = rendered.replace("@DOMAIN@", domain)
    out.write_text(rendered)
    out.chmod(0o755)
    print(f"hook: {out} (presets: {url}; tui: {tui_url}; engine: {engine_url})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
