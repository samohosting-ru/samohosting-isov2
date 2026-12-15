#!/usr/bin/env python3
"""Рендер answer.toml из build.toml (заготовка блока build/answer).

Понимает только те ключи, которые нужны S0/S1. Всё остальное появится вместе
с настоящим build/: валидация схемы, выбор DHCP/ZFS, подпись.

Использование:
    render-answer.py --build-toml build.toml --out devlab/out/answer.toml \
                     --ssh-pubkey-file devlab/keys/devlab_ed25519.pub
"""
from __future__ import annotations

import argparse
import secrets
import string
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def mac_filter(mac: str) -> str:
    """ID_NET_NAME_MAC имеет вид enxbc24115e1f90 — берём хвост без разделителей."""
    hexmac = mac.lower().replace(":", "").replace("-", "")
    if len(hexmac) != 12:
        raise SystemExit(f"некорректный MAC: {mac!r}")
    return f"*{hexmac}"


def load_or_create_password(path: Path) -> str:
    if path.exists():
        return path.read_text().strip()
    alphabet = string.ascii_letters + string.digits
    password = "".join(secrets.choice(alphabet) for _ in range(24))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(password + "\n")
    path.chmod(0o600)
    return password


def toml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--build-toml", default=str(ROOT / "build.toml"))
    ap.add_argument("--out", default=str(ROOT / "devlab/out/answer.toml"))
    ap.add_argument("--ssh-pubkey-file", action="append", default=[])
    ap.add_argument("--password-file", default=str(ROOT / "devlab/out/root-password"))
    args = ap.parse_args()

    with open(args.build_toml, "rb") as fh:
        cfg = tomllib.load(fh)

    identity = cfg["identity"]
    access = cfg["access"]
    storage = cfg["storage"]
    network = cfg["network"]

    raw_password = str(access.get("root_password", "generate"))
    if raw_password in {"", "generate"}:
        password = load_or_create_password(Path(args.password_file))
    else:
        # фиксированный пароль из build.toml — вшивается в ISO как есть
        password = raw_password

    keys = list(access.get("root_ssh_keys") or [])
    for path in args.ssh_pubkey_file:
        keys.append(Path(path).read_text().strip())
    if not keys:
        print("warning: нет root-ssh-ключей — вход только по паролю", file=sys.stderr)

    if storage["filesystem"] not in {"ext4", "xfs", "zfs", "btrfs"}:
        raise SystemExit(f"неизвестная ФС: {storage['filesystem']}")
    disk = str(storage.get("disk", "")).strip()
    if not disk:
        raise SystemExit("storage.disk обязателен: имя диска (sda/nvme0n1) или 'auto'")
    if storage["filesystem"] in {"ext4", "xfs"} and disk != "auto":
        # Один диск для ext4/xfs; /dev/ в answer не пишется.
        disk = disk.removeprefix("/dev/")

    mode = str(network.get("mode", "dhcp")).lower()
    if mode not in {"dhcp", "static"}:
        raise SystemExit(f"неизвестный network.mode: {mode!r} (ожидается dhcp или static)")

    fqdn = f"{identity['hostname']}.{identity['domain']}"
    dns = network.get("dns") or []

    if mode == "dhcp":
        network_lines = [
            'source = "from-dhcp"',
        ]
    else:
        for key in ("cidr", "gateway", "dns", "mac"):
            if not network.get(key):
                raise SystemExit(f"network.mode='static': обязателен ключ network.{key}")
        network_lines = [
            'source = "from-answer"',
            f"cidr = {toml_str(network['cidr'])}",
            f"gateway = {toml_str(network['gateway'])}",
            *[f"dns = {toml_str(d)}" for d in dns[:1]],
            f"filter.ID_NET_NAME_MAC = {toml_str(mac_filter(network['mac']))}",
        ]

    lines = [
        "# Сгенерировано devlab/render-answer.py из build.toml — руками не править.",
        "",
        "[global]",
        'keyboard = "en-us"',
        'country = "ru"',
        f"fqdn = {toml_str(fqdn)}",
        f"mailto = {toml_str(identity['admin_email'])}",
        f"timezone = {toml_str(identity['timezone'])}",
        f"root-password = {toml_str(password)}",
        'reboot-mode = "power-off"   # чтобы VM не переустановилась с ISO по кругу',
        "root-ssh-keys = [",
        *[f"    {toml_str(k)}," for k in keys],
        "]",
        "",
        "[network]",
        *network_lines,
        "",
        "[disk-setup]",
        f"filesystem = {toml_str(storage['filesystem'])}",
        *(
            ['# selfhost-disk-auto', 'filter.DEVNAME = "/dev/[nsv]*"']
            if disk == "auto"
            else [f"disk-list = [{toml_str(disk)}]"]
        ),
        "",
        "[first-boot]",
        'source = "from-iso"',
        'ordering = "fully-up"   # qm/pct/pvesh уже доступны',
        "",
    ]

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines))
    print(f"answer file: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
