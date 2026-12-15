#!/usr/bin/env python3
"""Найти IP лабораторной VM в подсети моста по её MAC (для DHCP-установки).

Сканирует подсеть короткими TCP-подключениями к порту 22, чтобы заполнить
ARP-таблицу хоста, затем ищет в ней MAC VM. Это не требует агента внутри VM.

Использование:
    find-lab-ip.py --mac BC:24:11:5E:1F:90 --bridge vmbr0
"""
from __future__ import annotations

import argparse
import ipaddress
import re
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor


def neigh_ip(mac: str) -> str | None:
    # Только IPv4: IPv6 link-local (fe80::…) тоже может быть в ARP/neigh,
    # но SSH по нему в лабораторной сети не нужен.
    out = subprocess.run(["ip", "-4", "neigh", "show"], capture_output=True,
                         text=True).stdout
    mac_l = mac.lower()
    for line in out.splitlines():
        if f"lladdr {mac_l}" in line.lower():
            parts = line.split()
            if parts and "." in parts[0]:
                return parts[0]
    return None


def probe(ip: str) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.25)
    try:
        sock.connect((ip, 22))
    except OSError:
        # Даже отказ/RST или таймаут после ARP-ответа заполняет neighbor cache.
        pass
    finally:
        sock.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mac", required=True, help="MAC лабораторной VM")
    ap.add_argument("--bridge", default="vmbr0", help="сетевой мост хоста")
    args = ap.parse_args()

    found = neigh_ip(args.mac)
    if found:
        print(found)
        return 0

    out = subprocess.run(
        ["ip", "-4", "-o", "addr", "show", "dev", args.bridge],
        capture_output=True, text=True,
    ).stdout
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", out)
    if not match:
        return 1
    net = ipaddress.ip_interface(f"{match.group(1)}/{match.group(2)}").network
    hosts = [str(ip) for ip in net.hosts()]
    # Не сканируем гигантские сети целиком: лаборатория живёт в /24.
    if len(hosts) > 1024:
        hosts = hosts[:1024]

    with ThreadPoolExecutor(max_workers=128) as pool:
        list(pool.map(probe, hosts))

    for _ in range(50):
        found = neigh_ip(args.mac)
        if found:
            print(found)
            return 0
        time.sleep(0.1)
    return 1


if __name__ == "__main__":
    sys.exit(main())
