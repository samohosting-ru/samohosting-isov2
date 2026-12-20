#!/usr/bin/env python3
"""S2: discover → normalize → group → validate → snapshot каталога.

Читает локальный клон community-scripts/ProxmoxVE, извлекает приложения из
ct/*.sh и vm/*.sh, группирует по тегам и пишет snapshot JSON вместе с пресетами.

Запуск:
    python3 catalog/build.py --upstream /tmp/opencode/ProxmoxVE
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LOCAL_APPS = ROOT / "catalog/local-apps.toml"
OVERRIDES = ROOT / "catalog/overrides.toml"

# Базовые ОС-шаблоны: это не приложения, а пустые системы.
SKIP_CT_EXACT = {
    "almalinux", "alpine", "archlinux", "centos", "debian", "devuan",
    "fedora", "gentoo", "kalilinux", "opensuse", "rockylinux", "ubuntu",
    "pve-scripts-local",
}
SKIP_CT_PREFIX = ("add-", "clean-", "cron-")
# VM-установщики голых ОС; прикладные VM (haos, nextcloud, openwrt…) остаются.
SKIP_VM_EXACT = {
    "almalinux-vm", "alpine-vm", "archlinux-vm", "blissos-vm", "cachyos-vm",
    "debian-vm", "fedora-vm", "ubuntu-vm",
}

CLASS_DEFAULTS = {"cores": 2, "ram_mb": 1024, "disk_gb": 8}

# Приложения без тегов и неочевидные случаи: группа задаётся по слагу.
SLUG_GROUPS = {
    "docker-vm": "dev",
    "haos-vm": "home",
    "pimox-haos-vm": "home",
    "litellm": "dev",
    "mikrotik-routeros": "network",
    "minio": "files",
    "musicseerr": "media",
    "netbird-server": "network",
    "nextcloud-vm": "files",
    "owncloud-vm": "files",
    "openwrt-vm": "network",
    "opnsense-vm": "network",
    "truenas-vm": "files",
    "umbrel-os-vm": "files",
    "zimaos-vm": "files",
    "unifi-os-server-vm": "network",
    "waydroid-vm": "media",
    "allstarlink-vm": "media",
    "booklore": "productivity",
    "configarr": "media",
    "ezbookkeeping": "productivity",
    "freepbx": "productivity",
    "hister": "productivity",
}

APP_RE = re.compile(r'^APP="([^"]+)"', re.M)
TAGS_RE = re.compile(r'var_tags="\$\{var_tags:-([^}"]*)\}"')
RES_RE = re.compile(r'var_(cpu|ram|disk)="\$\{var_(?:cpu|ram|disk):-([^}"]+)\}"')
# VM-скрипты upstream задают ресурсы в default_settings как CORE_COUNT/RAM_SIZE/DISK_SIZE.
VM_RES_RE = re.compile(
    r'^\s*(CORE_COUNT|RAM_SIZE|DISK_SIZE)="?([0-9]+)G?"?', re.M)
UNPRIV_RE = re.compile(r'var_unprivileged="\$\{var_unprivileged:-([^}"]*)\}"')
OS_RE = re.compile(r'var_os="\$\{var_os:-([^}"]+)\}"')
OS_VER_RE = re.compile(r'var_version="\$\{var_version:-([^}"]+)\}"')


def git_info(upstream: Path) -> tuple[str | None, str | None]:
    try:
        commit = subprocess.run(
            ["git", "-C", str(upstream), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        date = subprocess.run(
            ["git", "-C", str(upstream), "log", "-1", "--format=%cd", "--date=short"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        return commit, date
    except Exception:
        return None, None


def parse_tags(text: str) -> list[str]:
    match = TAGS_RE.search(text)
    if not match:
        return []
    raw = re.split(r"[,;/ ]+", match.group(1))
    return sorted({item.strip().lower() for item in raw if item.strip()})


def parse_resources(text: str, kind: str = "ct") -> dict:
    """Берём максимальные значения: при ветках Debian/Alpine это консервативно."""
    found: dict[str, set[int]] = {}
    if kind == "vm":
        vm_fields = {
            "CORE_COUNT": "cores", "RAM_SIZE": "ram_mb", "DISK_SIZE": "disk_gb",
        }
        for name, value in VM_RES_RE.findall(text):
            found.setdefault(vm_fields[name], set()).add(int(value))
    else:
        for key, raw in RES_RE.findall(text):
            raw = raw.strip()
            if raw.isdigit():
                found.setdefault(key, set()).add(int(raw))

    resources: dict[str, int | bool] = {}
    estimated = False
    fields = (("cores", "cores"), ("ram_mb", "ram_mb"), ("disk_gb", "disk_gb")) \
        if kind == "vm" else (("cpu", "cores"), ("ram", "ram_mb"), ("disk", "disk_gb"))
    for key, field in fields:
        values = found.get(key)
        if values:
            resources[field] = max(values)
            if len(values) > 1:
                estimated = True
        else:
            resources[field] = CLASS_DEFAULTS[field]
            estimated = True
    resources["estimated"] = estimated
    return resources


def parse_privileged(text: str) -> bool:
    match = UNPRIV_RE.search(text)
    return bool(match and match.group(1).strip() == "0")


def parse_os(text: str) -> dict:
    """ОС/версия по умолчанию из CT-скрипта (если отличается от Debian 13)."""
    match = OS_RE.search(text)
    if not match:
        return {}
    os_name = match.group(1).strip()
    ver_match = OS_VER_RE.search(text)
    os_version = ver_match.group(1).strip() if ver_match else "13"
    if os_name == "debian" and os_version == "13":
        return {}
    return {"os": os_name, "os_version": os_version}


def load_groups(path: Path) -> list[dict]:
    data = yaml.safe_load(path.read_text())
    groups = data["groups"]
    ids = [group["id"] for group in groups]
    if len(ids) != len(set(ids)):
        raise SystemExit("дубли id в mapping/groups.yaml")
    return groups


def group_for(tags: list[str], groups: list[dict]) -> str:
    for group in groups:
        if set(group.get("tags") or []) & set(tags):
            return group["id"]
    return "other"


def has_ct_install_source(upstream: Path, slug: str) -> bool:
    """У CT-приложения в upstream есть установочный или addon-скрипт.

    В Community Scripts ``ct/<slug>.sh`` — обёртка; сама установка лежит в
    ``install/<slug>-install.sh``, а addon-приложения ставятся через
    ``tools/addon/<slug>.sh``. Если нет ни одного — это tombstone/удалённое
    приложение, в каталог оно попадать не должно.
    """
    return ((upstream / "install" / f"{slug}-install.sh").is_file()
            or (upstream / "tools" / "addon" / f"{slug}.sh").is_file())


def discover(upstream: Path, groups: list[dict]) -> tuple[list[dict], list[str]]:
    apps: list[dict] = []
    skipped: list[str] = []

    for kind in ("ct", "vm"):
        for script in sorted((upstream / kind).glob("*.sh")):
            slug = script.stem
            if kind == "ct":
                if slug in SKIP_CT_EXACT or slug.startswith(SKIP_CT_PREFIX):
                    skipped.append(f"{kind}/{slug}")
                    continue
                if not has_ct_install_source(upstream, slug):
                    skipped.append(f"{kind}/{slug} (нет install/addon)")
                    continue
            elif slug in SKIP_VM_EXACT:
                skipped.append(f"{kind}/{slug}")
                continue

            text = script.read_text(errors="replace")
            name_match = APP_RE.search(text)
            if not name_match:
                skipped.append(f"{kind}/{slug} (нет APP)")
                continue

            tags = parse_tags(text)
            app = {
                "id": slug,
                "name": name_match.group(1).strip(),
                "type": kind,
                "upstream": f"{kind}/{slug}.sh",
                "tags": tags,
                "group": SLUG_GROUPS.get(slug) or group_for(tags, groups),
                "privileged": parse_privileged(text),
                "resources": parse_resources(text, kind),
            }
            if kind == "ct":
                app.update(parse_os(text))
            apps.append(app)

    return apps, skipped


def load_presets(path: Path, app_ids: set[str]) -> tuple[list[dict], list[str]]:
    """Единый файл пресетов (TOML) — его же забирает wizard по ссылке."""
    presets, problems = [], []
    data = tomllib.loads(path.read_text())
    for item in data.get("preset", []):
        missing = [app for app in item.get("apps", []) if app not in app_ids]
        if missing:
            problems.append(f"{path.name}/{item.get('id')}: нет приложений {', '.join(missing)}")
        for field in ("id", "name", "apps"):
            if not item.get(field):
                problems.append(f"{path.name}: у пресета отсутствует {field}")
        presets.append({
            "id": item["id"],
            "name": item["name"],
            "pitch": item.get("pitch", ""),
            "apps": item["apps"],
            "min_ram_gb": item.get("min_ram_gb"),
            "recommended_ram_gb": item.get("recommended_ram_gb"),
            "min_cores": item.get("min_cores"),
            "min_disk_gb": item.get("min_disk_gb"),
        })
    if not presets:
        problems.append(f"{path.name}: нет ни одного пресета")
    return presets, problems


def load_local_apps(path: Path) -> list[dict]:
    """Приложения, которых нет в upstream (ставятся кодом движка)."""
    if not path.is_file():
        return []
    data = tomllib.loads(path.read_text())
    apps: list[dict] = []
    for item in data.get("app", []):
        res = item.get("resources") or {}
        apps.append({
            "id": item["id"],
            "name": item.get("name", item["id"]),
            "type": item.get("type", "ct"),
            "upstream": item.get("upstream", f"local/{item['id']}"),
            "tags": sorted({tag.strip().lower() for tag in item.get("tags", [])}),
            "group": item.get("group", "other"),
            "privileged": bool(item.get("privileged", False)),
            "resources": {
                "cores": int(res.get("cores", 1)),
                "ram_mb": int(res.get("ram_mb", 512)),
                "disk_gb": int(res.get("disk_gb", 2)),
                "estimated": bool(res.get("estimated", False)),
            },
        })
    return apps


def load_overrides(path: Path) -> list[dict]:
    """Точечные правки ресурсов/флагов поверх upstream-скриптов."""
    if not path.is_file():
        return []
    data = tomllib.loads(path.read_text())
    return list(data.get("app", []))


def apply_overrides(apps: list[dict], overrides: list[dict]) -> list[str]:
    """Применить overrides.toml к списку приложений, вернуть проблемы."""
    problems: list[str] = []
    by_id = {app["id"]: app for app in apps}
    for item in overrides:
        app_id = str(item.get("id") or "").strip()
        if not app_id:
            problems.append("overrides.toml: запись без id")
            continue
        app = by_id.get(app_id)
        if app is None:
            problems.append(f"overrides.toml: нет приложения {app_id}")
            continue
        applied = False
        for field, minimum, maximum in (
            ("cores", 1, 64), ("ram_mb", 128, 262144), ("disk_gb", 1, 4096),
        ):
            if field not in item:
                continue
            value = item[field]
            if not isinstance(value, int) or isinstance(value, bool):
                problems.append(f"overrides.toml/{app_id}: {field} не число")
                continue
            if not minimum <= value <= maximum:
                problems.append(
                    f"overrides.toml/{app_id}: {field}={value} вне "
                    f"диапазона {minimum}..{maximum}")
                continue
            app["resources"][field] = value
            applied = True
        if "privileged" in item:
            value = item["privileged"]
            if not isinstance(value, bool):
                problems.append(f"overrides.toml/{app_id}: privileged не bool")
            else:
                app["privileged"] = value
                applied = True
        if not applied:
            problems.append(f"overrides.toml/{app_id}: нет применимых полей")
    return problems


def validate(apps: list[dict], groups: list[dict]) -> list[str]:
    problems: list[str] = []
    ids = [app["id"] for app in apps]
    if len(ids) != len(set(ids)):
        problems.append("дубли слагов")

    group_ids = {group["id"] for group in groups}
    for app in apps:
        res = app["resources"]
        if not app["name"]:
            problems.append(f"{app['id']}: пустое имя")
        if app["group"] not in group_ids:
            problems.append(f"{app['id']}: неизвестная группа {app['group']}")
        if not 1 <= res["cores"] <= 64:
            problems.append(f"{app['id']}: cores={res['cores']}")
        if not 128 <= res["ram_mb"] <= 262144:
            problems.append(f"{app['id']}: ram={res['ram_mb']}")
        if not 1 <= res["disk_gb"] <= 4096:
            problems.append(f"{app['id']}: disk={res['disk_gb']}")
    return problems


def preset_totals(presets: list[dict], apps_by_id: dict[str, dict]) -> None:
    for preset in presets:
        totals = {"cores": 0, "ram_mb": 0, "disk_gb": 0}
        for app_id in preset["apps"]:
            app = apps_by_id.get(app_id)
            if app is None:
                # Проблема уже зафиксирована в load_presets().
                continue
            for key in totals:
                totals[key] += app["resources"][key]
        preset["resources"] = totals


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream", default="/tmp/opencode/ProxmoxVE")
    parser.add_argument("--out", default=str(ROOT / "catalog/snapshot/catalog.json"))
    parser.add_argument("--presets", default=str(ROOT / "catalog/presets.toml"))
    parser.add_argument("--overrides", default=str(OVERRIDES))
    parser.add_argument("--mapping", default=str(ROOT / "catalog/mapping/groups.yaml"))
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    upstream = Path(args.upstream)
    if not (upstream / "ct").is_dir():
        raise SystemExit(f"нет {upstream}/ct — укажи клон ProxmoxVE")

    groups = load_groups(Path(args.mapping))
    apps, skipped = discover(upstream, groups)
    apps.extend(load_local_apps(LOCAL_APPS))
    problems = apply_overrides(apps, load_overrides(Path(args.overrides)))
    problems.extend(validate(apps, groups))

    apps_by_id = {app["id"]: app for app in apps}
    presets, preset_problems = load_presets(Path(args.presets), set(apps_by_id))
    problems.extend(preset_problems)
    preset_totals(presets, apps_by_id)

    counts = {group["id"]: 0 for group in groups}
    for app in apps:
        counts[app["group"]] += 1

    commit, commit_date = git_info(upstream)
    snapshot = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "upstream": {
            "repo": "community-scripts/ProxmoxVE",
            "commit": commit,
            "commit_date": commit_date,
        },
        "groups": [
            {"id": group["id"], "name": group["name"], "apps": counts[group["id"]]}
            for group in groups
        ],
        "presets": presets,
        "apps": sorted(apps, key=lambda app: app["name"].lower()),
        "stats": {
            "apps": len(apps),
            "skipped": len(skipped),
            "estimated": sum(1 for app in apps if app["resources"]["estimated"]),
        },
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")

    print(f"snapshot: {out}")
    print(f"upstream: {commit} ({commit_date})")
    print(f"приложений: {len(apps)}, пропущено: {len(skipped)}, "
          f"оценочных ресурсов: {snapshot['stats']['estimated']}")
    for group in snapshot["groups"]:
        print(f"  {group['name']:<20} {group['apps']}")
    print("пресеты:")
    for preset in presets:
        res = preset["resources"]
        print(f"  {preset['name']:<22} {len(preset['apps'])} прил.  "
              f"{res['cores']} CPU / {res['ram_mb']} MB / {res['disk_gb']} GB")

    if problems:
        print("\nпроблемы:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        if args.strict:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
