#!/usr/bin/env python3
"""Патч initrd установочного ISO: подменить proxmox-fetch-answer обёрткой.

Обёртка (devlab/firstboot/disk-picker.sh) копируется в ISO как
/selfhost-disk-picker.sh, а в initrd в /init добавляется установка её вместо
/usr/bin/proxmox-fetch-answer в overlay-корне установщика до switch_root.

Использование:
    patch-initrd.py --source-iso proxmox-ve_9.2-1.iso \
                    --picker devlab/firstboot/disk-picker.sh \
                    --out devlab/out/initrd-picker.img
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ANCHOR = '    if [ -x "/mnt/.installer-mp/sbin/unconfigured.sh" ]; then\n'

INJECT = '''    # Selfhost: выбор диска и подтверждение перед автоустановкой.
    # Обёртка лежит в ISO (/cdrom/selfhost-disk-picker.sh), а здесь подменяем
    # proxmox-fetch-answer в overlay установщика до switch_root.
    if [ -f /mnt/selfhost-disk-picker.sh ] && \\
       [ -x /mnt/.installer-mp/usr/bin/proxmox-fetch-answer ]; then
        cp /mnt/.installer-mp/usr/bin/proxmox-fetch-answer \\
           /mnt/.installer-mp/usr/bin/proxmox-fetch-answer.real
        cp /mnt/selfhost-disk-picker.sh \\
           /mnt/.installer-mp/usr/bin/proxmox-fetch-answer
        chmod 755 /mnt/.installer-mp/usr/bin/proxmox-fetch-answer
    fi

'''


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kw)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-iso", required=True)
    ap.add_argument("--picker", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    source_iso = Path(args.source_iso)
    picker = Path(args.picker)
    out = Path(args.out)
    if not source_iso.is_file():
        raise SystemExit(f"нет исходного ISO: {source_iso}")
    if not picker.is_file():
        raise SystemExit(f"нет скрипта выбора диска: {picker}")

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="selfhost-initrd-",
                                     dir=str(out.parent)) as tmp:
        tmp_path = Path(tmp)
        initrd = tmp_path / "initrd.img"

        # 1. Достаём initrd из исходного ISO.
        run([
            "xorriso", "-osirrox", "on", "-indev", str(source_iso),
            "-extract", "/boot/initrd.img", str(initrd),
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not initrd.is_file():
            raise SystemExit("не удалось извлечь /boot/initrd.img из ISO")

        # 2. Распаковываем: zstd (или gzip) → cpio.
        header = initrd.read_bytes()[:2]
        if header == b"\x28\xb5":
            decomp = ["zstd", "-dc", str(initrd)]
        else:
            decomp = ["gzip", "-dc", str(initrd)]
        work = tmp_path / "root"
        work.mkdir()
        with subprocess.Popen(decomp, stdout=subprocess.PIPE) as dec:
            run(["cpio", "-idmu", "--quiet"], cwd=work, stdin=dec.stdout)
            dec.stdout.close()
            if dec.wait() != 0:
                raise SystemExit("ошибка распаковки initrd")

        # 3. Патчим /init.
        init_path = work / "init"
        if not init_path.is_file():
            raise SystemExit("в initrd нет /init")
        text = init_path.read_text()
        if text.count(ANCHOR) != 1:
            raise SystemExit(
                "не найден ожидаемый фрагмент /init для установки обёртки")
        if "/selfhost-disk-picker.sh" not in text:
            text = text.replace(ANCHOR, INJECT + ANCHOR, 1)
            init_path.write_text(text)
            init_path.chmod(0o755)

        # 4. Собираем cpio и сжимаем zstd.
        with subprocess.Popen(
            ["find", ".", "-print0"], cwd=work, stdout=subprocess.PIPE
        ) as finder:
            cpio = run([
                "cpio", "--null", "-o", "--format=newc", "--quiet",
            ], cwd=work, stdin=finder.stdout, stdout=subprocess.PIPE)
            finder.stdout.close()
            if finder.wait() != 0:
                raise SystemExit("ошибка find при сборке initrd")

        with out.open("wb") as fh:
            proc = subprocess.Popen(
                ["zstd", "-q", "-T0", "-3", "-c"], stdin=subprocess.PIPE,
                stdout=fh,
            )
            assert proc.stdin is not None
            proc.stdin.write(cpio.stdout)
            proc.stdin.close()
            if proc.wait() != 0:
                raise SystemExit("ошибка сжатия initrd")

    print(f"initrd с обёрткой: {out} ({out.stat().st_size} байт)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
