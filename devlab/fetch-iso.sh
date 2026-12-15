#!/usr/bin/env bash
# Скачать официальный PVE ISO и проверить sha256. Повторный запуск ничего не делает.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

mkdir -p "$ISO_DIR" "$OUT_DIR"

if [[ -f "$ISO_DIR/$SRC_ISO" ]]; then
  if echo "$SRC_ISO_SHA256  $ISO_DIR/$SRC_ISO" | sha256sum -c --status -; then
    echo "ISO уже на месте и совпадает по sha256: $ISO_DIR/$SRC_ISO"
    exit 0
  fi
  echo "sha256 не совпал — перекачиваю"
  rm -f "$ISO_DIR/$SRC_ISO"
fi

echo "скачиваю $SRC_ISO_URL"
curl -fL --progress-bar -o "$ISO_DIR/$SRC_ISO.tmp" "$SRC_ISO_URL"
echo "$SRC_ISO_SHA256  $ISO_DIR/$SRC_ISO.tmp" | sha256sum -c -
mv "$ISO_DIR/$SRC_ISO.tmp" "$ISO_DIR/$SRC_ISO"
echo "готово: $ISO_DIR/$SRC_ISO"
