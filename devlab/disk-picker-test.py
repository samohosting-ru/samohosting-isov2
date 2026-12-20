#!/usr/bin/env python3
"""Автотест экрана выбора/подтверждения диска (devlab/firstboot/disk-picker.sh).

Гоняет обёртку через pty с фейковым /sys/block и проверяет сценарии:
выбор по умолчанию (SATA SSD), переключение на NVMe, один диск, явный
disk-list, отсутствие дисков.

    python3 devlab/disk-picker-test.py
"""
from __future__ import annotations

import os
import pty
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "devlab/firstboot/disk-picker.sh"


def mkdisk(root: Path, name: str, size_sec: int, rot: int,
           removable: int, model: str) -> None:
    d = root / name
    (d / "queue").mkdir(parents=True, exist_ok=True)
    (d / "device").mkdir(parents=True, exist_ok=True)
    (d / "size").write_text(f"{size_sec}\n")
    (d / "queue" / "rotational").write_text(f"{rot}\n")
    (d / "removable").write_text(f"{removable}\n")
    (d / "device" / "model").write_text(f"{model}\n")


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="picker-test-"))
    try:
        shutil.copy(SRC, base / "proxmox-fetch-answer")
        (base / "proxmox-fetch-answer").chmod(0o755)
        real = base / "proxmox-fetch-answer.real"
        real.write_text(
            '#!/bin/bash\n'
            'if [ "$1" = "vlan-id" ]; then echo; exit 0; fi\n'
            'cat "$FAKE_ANSWER"\n'
        )
        real.chmod(0o755)

        def run_case(name: str, disks: list, answer: str, keys: list,
                     expect_rc: int | None = 0, expect_out_sub: str = "",
                     ipv4: str = "192.168.1.50", blocked: bool = False,
                     expect_small: bool | None = None) -> str:
            sysb = base / f"sys-{name}"
            sysb.mkdir()
            for d in disks:
                mkdisk(sysb, *d)
            ans = base / f"answer-{name}.toml"
            ans.write_text(answer)
            master, slave = pty.openpty()
            env = os.environ.copy()
            env.update({
                "SELFHOST_PICKER_TTY": os.ttyname(slave),
                "SELFHOST_SYS_BLOCK": str(sysb),
                "SELFHOST_FETCH_ANSWER_REAL": str(real),
                "FAKE_ANSWER": str(ans),
                "SELFHOST_PICKER_IPV4": ipv4,
            })
            p = subprocess.Popen(
                [str(base / "proxmox-fetch-answer")],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
            )
            ui = b""
            for key in keys:
                end = time.time() + 0.5
                while time.time() < end:
                    r, _, _ = select.select([master], [], [], 0.1)
                    if r:
                        try:
                            ui += os.read(master, 65536)
                        except OSError:
                            break
                os.write(master, key)
            end = time.time() + 2
            while p.poll() is None and time.time() < end:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        ui += os.read(master, 65536)
                    except OSError:
                        break
            if blocked:
                end = time.time() + 1.0
                while time.time() < end:
                    r, _, _ = select.select([master], [], [], 0.1)
                    if r:
                        try:
                            ui += os.read(master, 65536)
                        except OSError:
                            break
                assert p.poll() is None, (name, "процесс завершился без сети")
                ui_text = ui.decode("utf-8", "replace")
                os.close(master)
                os.close(slave)
                assert "сеть по DHCP не получена" in ui_text, (name, ui_text[-600:])
                assert "0.0.0.0" in ui_text, (name, ui_text[-600:])
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
                return ui_text
            p.wait(timeout=5)
            out = p.stdout.read().decode()
            err = p.stderr.read().decode()
            os.close(master)
            os.close(slave)
            ui_text = ui.decode("utf-8", "replace")
            assert p.returncode == expect_rc, (name, p.returncode, err)
            assert expect_out_sub in out, (name, out)
            if expect_rc == 0:
                assert "Сеть (DHCP): 192.168.1.50" in ui_text, (name, ui_text[:300])
                assert "Продолжить" in ui_text, (name, ui_text[:200])
                assert "первая часть установки ОС" in ui_text, (name, ui_text[-600:])
                assert "Удалите установочную флешку" in ui_text or \
                    "удалите установочную флешку" in ui_text, (name, ui_text[-600:])
                assert "Понял, начинаем установку!" in ui_text, (name, ui_text[-600:])
                assert "Подсказка: если после включения - не происходит продолжение" in ui_text, (name, ui_text[-800:])
                assert "установки, проверьте в настройках BIOS, что загрузка выбрана" in ui_text, (name, ui_text[-800:])
                assert "с диска, который Вы выбрали на предыдущем экране." in ui_text, (name, ui_text[-800:])
                if expect_small is True:
                    assert "Важно! выбранный диск менее размера достаточного для" in ui_text, (name, ui_text[:800])
                    assert "ручная установка выбранных приложений" in ui_text, (name, ui_text[:800])
                elif expect_small is False:
                    assert "ручная установка выбранных приложений" not in ui_text, (name, ui_text[:800])
            return ui_text

        auto_answer = (
            '[disk-setup]\nfilesystem = "ext4"\n'
            '# selfhost-disk-auto\nfilter.DEVNAME = "/dev/[nsv]*"\n'
        )
        disks = [
            # 120 GiB — проходит порог рекомендуемого набора (114 GB).
            ("sda", 251658240, 0, 0, "SATA SSD MODEL"),
            ("nvme0n1", 536870912, 0, 0, "NVME MODEL"),
            # 8 GiB — меньше порога: только ручная установка.
            ("sdb", 16777216, 1, 0, "SATA HDD MODEL"),
            ("sdc", 4194304, 0, 1, "USB STICK"),
            ("loop0", 1024, 0, 0, "LOOP"),
        ]
        ui = run_case("default", disks, auto_answer, [b"\r", b"\r", b"\r"],
                      expect_out_sub='disk-list = ["sda"]', expect_small=False)
        assert "SATA SSD MODEL" in ui and "USB STICK" not in ui
        assert "LOOP" not in ui and "Уважаемый пользователь" in ui
        run_case("nvme", disks, auto_answer, [b"\x1b[B", b"\r", b"\r", b"\r"],
                 expect_out_sub='disk-list = ["nvme0n1"]', expect_small=False)
        run_case("single", [disks[0]], auto_answer, [b"\r", b"\r"],
                 expect_out_sub='disk-list = ["sda"]', expect_small=False)
        explicit = (
            '[disk-setup]\nfilesystem = "ext4"\ndisk-list = ["sdb"]\n'
        )
        run_case("explicit", disks, explicit, [b"\r", b"\r"],
                 expect_out_sub='disk-list = ["sdb"]', expect_small=True)
        run_case("smallauto", [disks[2]], auto_answer, [b"\r", b"\r"],
                 expect_out_sub='disk-list = ["sdb"]', expect_small=True)
        run_case("nodhcp", disks, auto_answer, [b"\r"],
                 ipv4="", blocked=True)
        run_case("nodisk", [], auto_answer, [b"\r"], expect_rc=1)
        print("disk-picker: все сценарии ok")
        return 0
    finally:
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
