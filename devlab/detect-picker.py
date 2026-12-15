#!/usr/bin/env python3
"""Определить, что на консоли VM показан экран подтверждения/выбора диска.

Делает screendump через QMP и ищет жёлтые пиксели заголовка/кнопки «Продолжить»
на тёмном фоне. Нужен devlab/run.sh, чтобы автоматически нажать Enter на экране
подтверждения при холодной установке.

    detect-picker.py <vmid>   # код 0 — экран найден, 1 — нет
"""
from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
from pathlib import Path


def read_ppm(data: bytes) -> tuple[int, int, bytes]:
    pos = 0
    n = len(data)

    def token() -> bytes:
        nonlocal pos
        while pos < n:
            if data[pos:pos + 1] == b"#":
                while pos < n and data[pos:pos + 1] != b"\n":
                    pos += 1
            elif data[pos:pos + 1] in b" \t\r\n":
                pos += 1
            else:
                break
        start = pos
        while pos < n and data[pos:pos + 1] not in b" \t\r\n":
            pos += 1
        return data[start:pos]

    magic = token()
    if magic != b"P6":
        raise ValueError(f"не PPM: {magic!r}")
    width = int(token())
    height = int(token())
    maxval = int(token())
    if maxval != 255:
        raise ValueError(f"неподдерживаемый maxval: {maxval}")
    # После maxval ровно один пробельный символ перед бинарными данными.
    if pos < n and data[pos:pos + 1] in b" \t\r\n":
        pos += 1
    return width, height, data[pos:]


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: detect-picker.py <vmid>", file=sys.stderr)
        return 2
    vmid = sys.argv[1]
    tmp = tempfile.NamedTemporaryFile(
        prefix="selfhost-picker-", suffix=".ppm", delete=False)
    tmp.close()
    path = Path(tmp.name)
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(f"/var/run/qemu-server/{vmid}.qmp")
        sock.settimeout(5)
        f = sock.makefile("rwb", buffering=0)

        def read_msg():
            while True:
                line = f.readline()
                if not line:
                    raise RuntimeError("QMP закрыл соединение")
                msg = json.loads(line)
                if "event" in msg:
                    continue
                return msg

        read_msg()
        f.write(json.dumps({"execute": "qmp_capabilities"}).encode() + b"\n")
        read_msg()
        f.write(json.dumps({
            "execute": "screendump",
            "arguments": {"filename": str(path)},
        }).encode() + b"\n")
        resp = read_msg()
        if "error" in resp:
            return 1
        sock.close()

        if not path.is_file() or path.stat().st_size == 0:
            return 1
        width, height, pixels = read_ppm(path.read_bytes())
        total = width * height
        if len(pixels) < total * 3:
            return 1
        yellow = 0
        dark = 0
        for i in range(0, total * 3, 3):
            r, g, b = pixels[i], pixels[i + 1], pixels[i + 2]
            if r > 170 and g > 130 and b < 100:
                yellow += 1
            if r < 40 and g < 40 and b < 40:
                dark += 1
        # На экране выбора есть жёлтый заголовок/кнопка и почти чёрный фон.
        return 0 if yellow > 250 and dark / total > 0.70 else 1
    except Exception:
        return 1
    finally:
        try:
            path.unlink()
        except OSError:
            pass


if __name__ == "__main__":
    sys.exit(main())
