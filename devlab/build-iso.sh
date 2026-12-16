#!/usr/bin/env bash
# Собрать наш установочный ISO: answer-файл + firstboot-хук внутрь официального ISO.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

"$DEVLAB_DIR/fetch-iso.sh"

mkdir -p "$KEYS_DIR" "$OUT_DIR"
chmod 700 "$KEYS_DIR" "$OUT_DIR"

if [[ ! -f "$SSH_KEY" ]]; then
  ssh-keygen -q -t ed25519 -N "" -C "devlab@$(hostname)" -f "$SSH_KEY"
  chmod 600 "$SSH_KEY"
  echo "создан ключ $SSH_KEY"
fi

python3 "$DEVLAB_DIR/render-answer.py" \
  --build-toml "$BUILD_TOML" \
  --out "$ANSWER_FILE" \
  --ssh-pubkey-file "${SSH_KEY}.pub"

chmod +x "$FIRSTBOOT_HOOK"
proxmox-auto-install-assistant validate-answer "$ANSWER_FILE"

# Хук — шаблон: presets_url из build.toml подставляется в копию, которая идёт в ISO.
HOOK_RENDERED="$OUT_DIR/install-firstboot.sh"
python3 "$DEVLAB_DIR/render-hook.py" --build-toml "$BUILD_TOML" --out "$HOOK_RENDERED"

proxmox-auto-install-assistant prepare-iso "$ISO_DIR/$SRC_ISO" \
  --fetch-from iso \
  --answer-file "$ANSWER_FILE" \
  --on-first-boot "$HOOK_RENDERED" \
  --output "$BUILD_ISO_PATH"

# --- Экран подтверждения/выбора диска перед автоустановкой -------------------
# Штатного pre-install хука в Proxmox auto-installer нет, поэтому в initrd
# подменяем proxmox-fetch-answer обёрткой, а сам скрипт кладём в корень ISO.
PICKER="$OUT_DIR/disk-picker.sh"
python3 - "$DEVLAB_DIR" "$PICKER" <<'PICKER_RENDER'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from wizard_dist import recommended_disk_required_gb, render_disk_picker
out = Path(sys.argv[2])
out.write_text(render_disk_picker())
out.chmod(0o755)
print(f"disk-picker: порог рекомендуемого диска {recommended_disk_required_gb()} GB")
PICKER_RENDER
PATCHED_INITRD="$OUT_DIR/initrd-picker.img"
python3 "$DEVLAB_DIR/patch-initrd.py" \
  --source-iso "$ISO_DIR/$SRC_ISO" \
  --picker "$PICKER" \
  --out "$PATCHED_INITRD"

ISO_UUID="$(xorriso -dev "$BUILD_ISO_PATH" -report_system_area cmd 2>/dev/null \
  | awk '/^-volume_date uuid /{gsub(/\x27/,"",$3); print $3; exit}')"
XORRISO_ARGS=(-boot_image any keep)
[[ -n "$ISO_UUID" ]] && XORRISO_ARGS+=(-volume_date uuid "$ISO_UUID")
xorriso "${XORRISO_ARGS[@]}" -dev "$BUILD_ISO_PATH" \
  -map "$PICKER" /selfhost-disk-picker.sh \
  -map "$PATCHED_INITRD" /boot/initrd.img >/dev/null

echo "== inspect-iso =="
proxmox-auto-install-assistant inspect-iso "$BUILD_ISO_PATH"
