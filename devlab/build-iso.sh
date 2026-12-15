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

echo "== inspect-iso =="
proxmox-auto-install-assistant inspect-iso "$BUILD_ISO_PATH"
