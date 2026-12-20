#!/usr/bin/env bash
# Собрать файлы wizard/движка/каталога для публикации на GitHub.
#
# ISO-хук и лаунчер забирают эти файлы по URL из build.toml [wizard] и
# [catalog].presets_url. Содержимое dist-каталога можно класть в корень
# ветки GitHub как есть:
#   wizard-tui.py, install-engine.py, catalog.json, presets.toml,
#   run-wizard.sh, start-samohosting.sh, remove-samohosting.sh
#
# По умолчанию результат кладётся в dist/ в корне репозитория (он публикуется
# в GitHub и на него указывают URL-ы из build.toml).
#
# Использование:
#   devlab/build-dist.sh [--out DIR]
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

OUT="${ROOT_DIR}/dist"
if [[ "${1:-}" == "--out" ]]; then
  OUT="${2:?--out требует каталог}"
fi
mkdir -p "$OUT"

# Движок публикуется с подставленным JS мониторов Uptime Kuma,
# TUI — с подставленным URL пресетов.
python3 - "$ROOT_DIR" "$OUT" <<'PY'
import sys, tomllib
from pathlib import Path
root = Path(sys.argv[1])
out = Path(sys.argv[2])
sys.path.insert(0, str(root / "devlab"))
from wizard_dist import render_engine, render_tui
cfg = tomllib.load(open(root / "build.toml", "rb"))
presets_url = (cfg.get("catalog") or {}).get("presets_url", "").strip()
(out / "install-engine.py").write_text(render_engine())
(out / "wizard-tui.py").write_text(render_tui(presets_url))
PY
cp "${ROOT_DIR}/catalog/snapshot/catalog.json" "${OUT}/catalog.json"
cp "${ROOT_DIR}/catalog/presets.toml" "${OUT}/presets.toml"
cp "${ROOT_DIR}/devlab/firstboot/run-wizard.sh" "${OUT}/run-wizard.sh"
cp "${ROOT_DIR}/devlab/firstboot/start-samohosting.sh" "${OUT}/start-samohosting.sh"
cp "${ROOT_DIR}/devlab/firstboot/remove-samohosting.sh" "${OUT}/remove-samohosting.sh"
chmod +x "${OUT}/wizard-tui.py" "${OUT}/install-engine.py" \
         "${OUT}/run-wizard.sh" "${OUT}/start-samohosting.sh" \
         "${OUT}/remove-samohosting.sh"

# Проверки: синтаксис, валидный JSON, никаких нераскрытых плейсхолдеров.
rm -rf "${OUT}/__pycache__"
python3 - "${OUT}" <<'PY'
import ast, json, sys
from pathlib import Path
out = Path(sys.argv[1])
json.load(open(out / "catalog.json", encoding="utf-8"))
for name in ("wizard-tui.py", "install-engine.py"):
    text = (out / name).read_text()
    ast.parse(text, filename=name)
for name in ("run-wizard.sh", "start-samohosting.sh", "remove-samohosting.sh"):
    if not (out / name).is_file():
        raise SystemExit(f"{name}: отсутствует в dist")
    text = (out / name).read_text()
    for marker in ("@KUMA_MONITORS_JS@", "@PRESETS_URL@", "@REMOVE_SAMOHOSTING_SH@"):
        if marker in text:
            raise SystemExit(f"{name}: не раскрыт {marker}")
print("dist ok:", ", ".join(sorted(p.name for p in out.iterdir())))
PY

echo "== URL из build.toml =="
python3 - "${ROOT_DIR}/build.toml" <<'PY'
import sys, tomllib
cfg = tomllib.load(open(sys.argv[1], "rb"))
wizard = cfg.get("wizard") or {}
print("presets_url:", (cfg.get("catalog") or {}).get("presets_url", ""))
for key in ("tui_url", "engine_url", "catalog_url"):
    print(f"{key}: {wizard.get(key, '')}")
PY
echo "dist: ${OUT}"
