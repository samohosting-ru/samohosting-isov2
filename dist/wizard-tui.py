#!/usr/bin/env python3
"""Заглушка консольного wizard: проверка сети + каркас экранов. S2/S4 заменят содержимое."""
import curses
import datetime
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import urllib.request
from concurrent.futures import ThreadPoolExecutor


# Пресеты живут отдельно от ISO: забираем TOML по ссылке, кэшируем, при сбое
# используем кэш или встроенную копию из /opt/samohosting_installer/presets.toml.
PRESETS_URL_FILE = os.environ.get("SELFHOST_PRESETS_URL_FILE", "/etc/samohosting_installer/presets.url")
PRESETS_CACHE = "/var/lib/samohosting_installer/presets.toml"
PRESETS_BUNDLED = "/opt/samohosting_installer/presets.toml"
DEFAULT_PRESETS_URL = os.environ.get(
    "SELFHOST_PRESETS_URL",
    "https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/dist/presets.toml",
)
CATALOG_PATH = os.environ.get("SELFHOST_CATALOG", "/var/lib/samohosting_installer/catalog.json")
STATE_FILE = os.environ.get("SELFHOST_STATE_FILE", "/run/selfhost-tui.state")
INSTALL_STATE_FILE = os.environ.get(
    "SELFHOST_INSTALL_STATE_FILE",
    "/var/lib/samohosting_installer/install-state.json",
)
CANCEL_FILE = "/var/lib/samohosting_installer/cancel.request"
LOG_DIR = os.environ.get("SELFHOST_LOG_DIR",
                         "/var/lib/samohosting_installer/logs")
INSTALL_SCRIPT = "/opt/samohosting_installer/install.py"
ENGINE_URL_FILE = "/etc/samohosting_installer/engine.url"
UPDATE_LOG = "/var/log/samohosting_installer-update.log"
BRAND = "=== Proxmox Samohosting Edition v2.0 (https://autoinstaller.samohosting.ru) ==="
FEATURED_ID = "samohosting-home"

PRESETS: list = []
PRESETS_STATUS = "загрузка..."
CATALOG_TOTAL = 0
_PENDING_LAUNCH_PID = 0


def presets_url():
    try:
        with open(PRESETS_URL_FILE) as fh:
            return fh.read().strip() or DEFAULT_PRESETS_URL
    except OSError:
        return DEFAULT_PRESETS_URL


def parse_presets(path):
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    items = []
    for item in data.get("preset", []):
        if item.get("id") and item.get("name") and item.get("apps"):
            items.append(item)
    return items


def fetch_presets():
    """Возвращает (статус, список). Порядок: URL → кэш → встроенный файл."""
    url = presets_url()
    if url:
        tmp = PRESETS_CACHE + ".tmp"
        try:
            os.makedirs(os.path.dirname(PRESETS_CACHE), exist_ok=True)
            cmd = ["curl", "-fsS", "--max-time", "8", "-o", tmp, url]
            if PROXY:
                cmd[1:1] = ["-x", PROXY]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
            if result.returncode == 0:
                items = parse_presets(tmp)
                if items:
                    os.replace(tmp, PRESETS_CACHE)
                    os.chmod(PRESETS_CACHE, 0o644)
                    return f"обновлены, {len(items)} шт.", items
        except Exception:
            pass

    for path, label in ((PRESETS_CACHE, "кэш"), (PRESETS_BUNDLED, "встроенные")):
        try:
            items = parse_presets(path)
            if items:
                return f"{label}, {len(items)} шт.", items
        except Exception:
            continue
    return "нет данных", []


class PresetsLoader(threading.Thread):
    def __init__(self, results):
        super().__init__(daemon=True)
        self.results = results

    def run(self):
        status, items = fetch_presets()
        self.results.put((status, items))


def menu_items(disk_blocked=False):
    suffix = f" ({CATALOG_TOTAL})" if CATALOG_TOTAL else ""
    featured = "Домашняя лаборатория by samohosting.ru"
    if disk_blocked:
        featured += " [недоступно: мал диск]"
    return [
        ("featured", featured),
        ("catalog", f"Ручной выбор приложений из каталога для установки{suffix}"),
        ("shell", "Выйти в консоль (логин Proxmox VE)"),
    ]


def featured_preset():
    for preset in PRESETS:
        if preset.get("id") == FEATURED_ID:
            return preset
    return {
        "id": FEATURED_ID,
        "name": "Домашняя лаборатория by samohosting.ru",
        "pitch": "Стартовый набор от samohosting.ru.",
        "apps": ["jellyfin"],
        "min_ram_gb": 8,
    }


def other_presets():
    return [preset for preset in PRESETS if preset.get("id") != FEATURED_ID]


def load_catalog():
    try:
        with open(CATALOG_PATH, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def catalog_groups(catalog):
    return list((catalog or {}).get("groups", []))


def apps_in_group(catalog, group_id):
    return [app for app in (catalog or {}).get("apps", [])
            if app.get("group") == group_id]


def app_by_id(catalog):
    return {app["id"]: app for app in (catalog or {}).get("apps", [])}


def fmt_app(app):
    res = app.get("resources") or {}
    mark = "~" if res.get("estimated") else ""
    return (f"{app.get('name', app.get('id'))}  [{app.get('type', '?')}]  "
            f"{mark}{res.get('cores', '?')} CPU / {mark}{res.get('ram_mb', '?')} MB / "
            f"{mark}{res.get('disk_gb', '?')} GB")


def fmt_duration(seconds) -> str:
    if seconds is None or seconds < 0:
        return "?"
    minutes, sec = divmod(int(seconds), 60)
    if minutes:
        return f"{minutes}м {sec:02d}с"
    return f"{sec}с"


def state_elapsed(state):
    """Сколько прошло с начала установки (или всего, если она завершена)."""
    try:
        started = datetime.datetime.fromisoformat(state.get("started_at"))
        if state.get("running"):
            end = datetime.datetime.now(datetime.timezone.utc)
        elif state.get("finished_at"):
            end = datetime.datetime.fromisoformat(state["finished_at"])
        else:
            end = datetime.datetime.now(datetime.timezone.utc)
        return max(0, int((end - started).total_seconds()))
    except Exception:
        return None


def selection_line(catalog, selected):
    if not selected:
        return "Выбрано: ничего"
    apps_map = app_by_id(catalog)
    names = []
    for app_id in sorted(selected):
        app = apps_map.get(app_id)
        names.append(app.get("name", app_id) if app else app_id)
    return f"Выбрано ({len(names)}): " + ", ".join(names)


def load_install_state():
    try:
        with open(INSTALL_STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return None


def engine_alive(state):
    """Жив ли процесс движка, записанный в state (pid + cmdline)."""
    pid = (state or {}).get("pid")
    if pid:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        except (ValueError, OSError):
            return False
        try:
            with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
                return b"install.py" in fh.read()
        except OSError:
            return False
    # Старый формат state без pid — ищем живой процесс движка.
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as fh:
                    if b"/opt/samohosting_installer/install.py" in fh.read():
                        return True
            except OSError:
                pass
    except OSError:
        pass
    return False


def running_install_state():
    """Вернуть state живой установки, если движок ещё работает."""
    state = load_install_state() or {}
    if state.get("running") and engine_alive(state):
        return state
    return None


def install_preset_from_state(state):
    """Собрать структуру пресета из install-state.json."""
    return {
        "name": state.get("name") or "набор",
        "apps": [item.get("id") for item in (state.get("apps") or [])
                 if item.get("id")],
    }


def request_install_cancel():
    """Попросить движок отменить установку и удалить текущий CT/VM."""
    try:
        os.makedirs(os.path.dirname(CANCEL_FILE), exist_ok=True)
        with open(CANCEL_FILE, "w", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now().isoformat(timespec='seconds')}\n")
        update_log("install cancel requested from TUI (debug log view)")
        return True
    except OSError:
        return False


def update_log(text):
    try:
        with open(UPDATE_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}\n")
    except OSError:
        pass


def refresh_engine():
    """Перед установкой обновляет движок из engine.url (fallback — текущий файл)."""
    try:
        with open(ENGINE_URL_FILE, encoding="utf-8") as fh:
            url = fh.read().strip()
    except OSError:
        return False
    if not url:
        return False
    tmp = INSTALL_SCRIPT + ".new"
    for _ in range(2):
        try:
            result = subprocess.run(
                ["/usr/bin/curl", "-fsSL", "--connect-timeout", "5",
                 "--max-time", "15", url, "-o", tmp],
                capture_output=True, timeout=20,
            )
        except Exception:
            continue
        if result.returncode == 0:
            check = subprocess.run(["/usr/bin/python3", "-m", "py_compile", tmp],
                                   capture_output=True)
            if check.returncode == 0:
                os.replace(tmp, INSTALL_SCRIPT)
                update_log(f"engine updated from {url}")
                return True
        try:
            os.remove(tmp)
        except OSError:
            pass
        update_log(f"engine update failed: {url}")
        time.sleep(1)
    return False


def _launch_pending():
    """Идёт ли уже отдельный процесс подготовки/запуска установки."""
    global _PENDING_LAUNCH_PID
    pid = _PENDING_LAUNCH_PID
    if not pid:
        return False
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            cmdline = fh.read()
    except OSError:
        _PENDING_LAUNCH_PID = 0
        return False
    if b"--refresh-and-launch" in cmdline or b"install.py" in cmdline:
        return True
    _PENDING_LAUNCH_PID = 0
    return False


def launch_install(preset):
    global _PENDING_LAUNCH_PID
    if _launch_pending():
        return False
    if running_install_state():
        return False
    apps = [app for app in (preset.get("apps") or []) if app]
    if not apps:
        return False
    # Старый/прерванный state и старая заявка на отмену не должны влиять на запуск.
    for path in (INSTALL_STATE_FILE, CANCEL_FILE):
        try:
            os.remove(path)
        except OSError:
            pass
    # Обновление движка с GitHub может занимать секунды (таймауты curl), поэтому
    # делаем его в отдельном процессе: TUI сразу переключает экран на прогресс,
    # не блокируется и не копит нажатия клавиш. После обновления helper делает
    # os.execv и становится самим install.py (тот же PID).
    # stdin=DEVNULL обязателен: движок и helper-скрипты не должны наследовать
    # /dev/tty1 от TUI (upstream stop_spinner делает `stty sane` и ломает cbreak).
    try:
        proc = subprocess.Popen(
            ["/usr/bin/python3", os.path.abspath(__file__),
             "--refresh-and-launch", "--apps", ",".join(apps),
             "--name", preset.get("name", "набор")],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        _PENDING_LAUNCH_PID = proc.pid
        return True
    except Exception:
        return False


def refresh_and_launch(argv):
    """Отдельный процесс: обновить движок и exec install.py."""
    apps, name = "", "набор"
    i = 0
    while i < len(argv):
        if argv[i] == "--apps" and i + 1 < len(argv):
            apps = argv[i + 1]
            i += 2
        elif argv[i] == "--name" and i + 1 < len(argv):
            name = argv[i + 1]
            i += 2
        else:
            i += 1
    if not apps:
        return 1
    refresh_engine()  # свежий движок из GitHub; если недоступен — используем текущий
    try:
        os.remove(INSTALL_STATE_FILE)
    except OSError:
        pass
    os.execv("/usr/bin/python3",
             ["/usr/bin/python3", INSTALL_SCRIPT, "--apps", apps, "--name", name])
    return 0


def search_apps(catalog, query):
    text = query.strip().lower()
    if not text or not catalog:
        return []
    found = [app for app in catalog.get("apps", [])
             if text in (app.get("name") or "").lower()
             or text in (app.get("id") or "").lower()]
    return sorted(found, key=lambda app: (app.get("name") or "").lower())


def wrap_text(text, width):
    words = text.split(" ")
    lines, current = [], ""
    for word in words:
        candidate = (current + " " + word).strip()
        if len(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def draw_browser(scr, title, rows, sel, scroll, hint, detail="", fit=None,
                 selected_line=""):
    scr.erase()
    h, w = scr.getmaxyx()

    def line(y, text, attr=0):
        if 0 <= y < h:
            scr.addnstr(y, 0, text[: w - 1], w - 1, attr)

    line(0, "=" * w, a_accent())
    line(1, BRAND, a_accent())
    line(2, "=" * w, a_accent())
    line(4, "  " + title, a_accent())

    sel_lines = wrap_text(selected_line, max(10, w - 4))[:3] if selected_line else []
    if sel_lines:
        sel_bottom = h - 3
        fit_top = h - 6 if len(sel_lines) == 1 else h - 7
    else:
        sel_bottom = None
        fit_top = h - 6

    visible = max(1, fit_top - 6)
    if not rows:
        line(6, "  (пусто)", a_gray())
    else:
        if sel < scroll:
            scroll = sel
        elif sel >= scroll + visible:
            scroll = sel - visible + 1
        scroll = max(0, min(scroll, max(0, len(rows) - visible)))
        for idx in range(scroll, min(len(rows), scroll + visible)):
            attr = a_selected() if idx == sel else a_white()
            prefix = "  > " if idx == sel else "    "
            line(6 + idx - scroll, prefix + rows[idx], attr)

    if detail:
        line(h - 4, "  " + detail, a_accent())
    if fit:
        draw_fit(scr, fit_top, fit, w)
    for index, text in enumerate(sel_lines):
        line(sel_bottom - (len(sel_lines) - 1) + index, "  " + text, a_white())
    line(h - 1, f"  {hint}   |   Esc - назад", a_gray())
    scr.refresh()
    return scroll

# Проверяем не «интернет вообще», а три ресурса, без которых установка не пойдёт:
# GitHub (каталог + скрипты), Debian (apt в контейнерах), Proxmox (шаблоны LXC и репозиторий).
CHECKS = [
    ("GitHub", os.environ.get(
        "SELFHOST_PROBE_GITHUB",
        "https://raw.githubusercontent.com/community-scripts/ProxmoxVE/main/README.md",
    )),
    ("Debian", os.environ.get(
        "SELFHOST_PROBE_DEBIAN",
        "https://deb.debian.org/debian/dists/trixie/Release",
    )),
    ("Proxmox", os.environ.get(
        "SELFHOST_PROBE_PROXMOX",
        "https://download.proxmox.com/debian/pve/dists/trixie/Release",
    )),
]
PROBE_EVERY = 15
STATE_TEXT = {
    "online": "интернет и репозитории доступны",
    "partial": "часть ресурсов недоступна",
    "proxy_fail": "прокси не отвечает",
    "local": "только локальная сеть, интернета нет",
    "offline": "сеть не настроена",
    None: "проверка...",
}

PROXY_FILE = os.environ.get("SELFHOST_PROXY_FILE", "/etc/samohosting_installer/proxy.url")


def load_proxy():
    try:
        with open(PROXY_FILE) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def save_proxy(value):
    os.makedirs(os.path.dirname(PROXY_FILE), exist_ok=True)
    with open(PROXY_FILE, "w") as fh:
        fh.write(value + "\n")
    os.chmod(PROXY_FILE, 0o600)


def redact_proxy(value):
    """Не показываем логин/пароль прокси на экране."""
    if not value:
        return ""
    if "@" in value and "://" in value:
        scheme, rest = value.split("://", 1)
        return f"{scheme}://***@{rest.split('@', 1)[1]}"
    return value


PROXY = load_proxy()


def init_colors():
    if not curses.has_colors():
        return
    try:
        curses.start_color()
        bg = curses.COLOR_BLACK
        try:
            # Фон терминала по умолчанию: в Web Shell Proxmox ANSI-«чёрный» (40)
            # отличается от фона терминала и даёт серые плашки под текстом.
            curses.use_default_colors()
            bg = -1
        except curses.error:
            pass
        if curses.COLORS >= 16:
            # Жёлтый #FFFF00 (bright yellow) для шапки и выделения, белый (15),
            # серый #797272 (8), зелёный (10) для сети, красный (9) для ошибок.
            yellow, white, gray, green, red = 11, 15, 8, 10, 9
            # В linux-16color яркий фон (11) кодируется как SGR 43;5 (bg 3 +
            # blink). На VGA blink не сбрасывается перед следующими строками,
            # и фон по умолчанию превращается в «яркий чёрный» (серый #797272),
            # заливая текст. На Linux-консоли берём обычный цвет 3 (палитра 3
            # выставлена в #FFFF00 в run-wizard.sh); в xterm — яркий 11.
            selected_bg = 3 if os.environ.get("TERM", "").startswith("linux") else yellow
        else:
            yellow, white, gray = curses.COLOR_YELLOW, curses.COLOR_WHITE, curses.COLOR_WHITE
            green, red = curses.COLOR_GREEN, curses.COLOR_RED
            selected_bg = curses.COLOR_YELLOW
        curses.init_pair(1, yellow, bg)
        curses.init_pair(2, white, bg)
        curses.init_pair(3, gray, bg)
        curses.init_pair(4, curses.COLOR_BLACK, selected_bg)
        curses.init_pair(5, green, bg)
        curses.init_pair(6, red, bg)
        # Оранжевый на VGA недостижим: ближайший — обычный жёлтый (brown, 3).
        curses.init_pair(7, curses.COLOR_YELLOW, bg)
    except curses.error:
        pass


def cp(pair, fallback=0):
    if not curses.has_colors():
        return fallback
    try:
        return curses.color_pair(pair)
    except curses.error:
        return fallback


def a_accent():
    return cp(1, 0) | curses.A_BOLD


def a_white():
    return cp(2, 0)


def a_gray():
    if curses.has_colors() and curses.COLORS >= 16:
        return cp(3, 0)
    return cp(3, curses.A_DIM) | curses.A_DIM


def a_selected():
    return cp(4, curses.A_REVERSE) | curses.A_BOLD


def a_online():
    return cp(5, 0) | curses.A_BOLD


def a_error():
    return cp(6, 0) | curses.A_BOLD


def a_warn():
    return cp(7, 0)


def host_ip():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=2)
        parts = out.stdout.split()
        return parts[0] if parts else "?"
    except Exception:
        return "?"


def guest_storage():
    """Свободное место там, куда реально встанут контейнеры/VM."""
    for name in ("local-lvm", "local"):
        try:
            out = subprocess.run(
                ["pvesm", "status", "--storage", name],
                capture_output=True, text=True, timeout=3,
            )
            rows = [row for row in out.stdout.strip().splitlines() if row.strip()]
            if len(rows) >= 2:
                cols = rows[1].split()
                return name, int(cols[3]) // (1024 * 1024), int(cols[5]) // (1024 * 1024)
        except Exception:
            continue
    return None


def system_disk_gb():
    """Размер физического/виртуального диска, на котором смонтирован корень /."""
    try:
        result = subprocess.run(
            ["lsblk", "-b", "-J", "-o", "NAME,SIZE,TYPE,MOUNTPOINTS"],
            capture_output=True, text=True, timeout=3,
        )
        data = json.loads(result.stdout or "{}")

        def has_root(node):
            mps = list(node.get("mountpoints") or [])
            if node.get("mountpoint"):
                mps.append(node.get("mountpoint"))
            if "/" in mps:
                return True
            return any(has_root(child) for child in node.get("children") or [])

        for dev in data.get("blockdevices") or []:
            if dev.get("type") == "disk" and has_root(dev):
                return int(dev.get("size") or 0) // (1024 ** 3)
    except Exception:
        pass
    return 0


def host_facts():
    """CPU, RAM и диск — чтобы пользователь видел, что железо определено верно."""
    cpu = os.cpu_count() or 0
    mem_total_gb = mem_avail_gb = 0
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                if key == "MemTotal":
                    mem_total_gb = int(rest.split()[0]) // 1024 // 1024
                elif key == "MemAvailable":
                    mem_avail_gb = int(rest.split()[0]) // 1024 // 1024
    except OSError:
        pass

    storage = guest_storage()
    if storage:
        storage_name, disk_total_gb, disk_free_gb = storage
    else:
        try:
            usage = shutil.disk_usage("/")
            storage_name = "/"
            disk_total_gb = usage.total // (1024 ** 3)
            disk_free_gb = usage.free // (1024 ** 3)
        except OSError:
            storage_name, disk_total_gb, disk_free_gb = "?", 0, 0
    return (cpu, mem_total_gb, mem_avail_gb, storage_name, disk_total_gb,
            disk_free_gb, system_disk_gb())


def http_ok(url, proxy=None, attempts=2, timeout=8):
    """curl умеет и HTTP(S), и SOCKS5/SOCKS5h. Повтор — против разовых сбоев."""
    cmd = ["curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
           "--max-time", str(timeout)]
    if proxy:
        cmd += ["-x", proxy]
    cmd.append(url)
    for attempt in range(attempts):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 3)
            if out.returncode == 0 and out.stdout.strip()[:1] in ("2", "3"):
                return True
        except Exception:
            pass
        if attempt + 1 < attempts:
            time.sleep(0.5)
    return False


def has_lan_ip():
    try:
        out = subprocess.run(
            ["ip", "-4", "-o", "addr", "show", "scope", "global"],
            capture_output=True, text=True, timeout=2,
        )
        return out.returncode == 0 and bool(out.stdout.strip())
    except Exception:
        return False


def probe_network():
    """online = все ресурсы ок; partial = GitHub ок, но репозитории недоступны."""
    proxy = PROXY
    with ThreadPoolExecutor(max_workers=len(CHECKS)) as pool:
        results = list(pool.map(lambda check: http_ok(check[1], proxy), CHECKS))
    failed = [name for (name, _), ok in zip(CHECKS, results) if not ok]
    if "GitHub" in failed:
        if proxy:
            return "proxy_fail", failed
        return ("local" if has_lan_ip() else "offline"), failed
    return ("online" if not failed else "partial"), failed


class Prober(threading.Thread):
    """Проба в фоне, чтобы экран не замирал на время таймаута."""

    def __init__(self, results):
        super().__init__(daemon=True)
        self.results = results

    def run(self):
        state, failed = probe_network()
        self.results.put((state, failed, time.time()))


def catalog_summary(catalog):
    if not catalog:
        return "не загружен"
    stats = catalog.get("stats") or {}
    total = stats.get("apps") or len(catalog.get("apps") or [])
    return f"Community Scripts обновлён, {total} приложений"


HYPERVISOR_RESERVE_MB = 1536
# Запас под PVE (root, swap, метаданные LVM, свободные extents) при оценке
# достаточности системного диска для рекомендуемого набора.
AUTO_DISK_RESERVE_GB = 32


def preset_resources(preset, catalog):
    apps_map = app_by_id(catalog)
    total = {"cores": 0, "ram_mb": 0, "disk_gb": 0}
    for app_id in (preset or {}).get("apps", []):
        app = apps_map.get(app_id)
        if not app:
            continue
        resources = app.get("resources") or {}
        for key in total:
            total[key] += int(resources.get(key) or 0)
    return total


def recommended_disk_required_gb(preset, catalog):
    """Минимальный системный диск для набора: сумма дисков приложений + запас PVE."""
    if not catalog or not preset:
        return 0
    need = preset_resources(preset, catalog).get("disk_gb") or 0
    if need <= 0:
        return 0
    return int(need) + AUTO_DISK_RESERVE_GB


def disk_shortage_blocked(preset, catalog, facts):
    """True, если системный диск слишком мал для автоустановки базового пресета."""
    required = recommended_disk_required_gb(preset, catalog)
    system_disk = facts[6] if len(facts) > 6 else 0
    if required <= 0 or system_disk <= 0:
        return False
    return system_disk < required


def fit_verdict(preset, catalog, facts):
    """Мягкая рекомендация: сравнивает набор с железом (кроме гейта автонабора)."""
    if not catalog or not preset:
        return "unknown", "Ресурсы: каталог не загружен, проверить нельзя", None

    need = preset_resources(preset, catalog)
    cpu, mem_total_gb, _, _, _, disk_free_gb = facts[:6]
    ram_limit = max(0, mem_total_gb * 1024 - HYPERVISOR_RESERVE_MB)
    disk_limit = max(0, disk_free_gb)

    def level(required, limit, tight_ratio):
        if required > limit:
            return "fail"
        if required > limit * tight_ratio:
            return "warn"
        return "ok"

    cpu_level = level(need["cores"], cpu, 1.0)
    ram_level = level(need["ram_mb"], ram_limit, 0.8)
    disk_level = level(need["disk_gb"], disk_limit, 0.85)

    levels = (cpu_level, ram_level, disk_level)
    overall = "fail" if "fail" in levels else ("warn" if "warn" in levels else "ok")

    if overall == "ok":
        line1 = (f"Ресурсов достаточно: {need['cores']} CPU / "
                 f"{need['ram_mb'] // 1024} GB RAM / {need['disk_gb']} GB диска.")
    else:
        line1 = (f"Внимание: для набора рекомендуем {need['cores']} CPU / "
                 f"{need['ram_mb'] // 1024} GB RAM / {need['disk_gb']} GB диска.")

    segments = [
        ("Ваша система: ", None),
        (f"{cpu} CPU", cpu_level),
        (" / ", None),
        (f"{mem_total_gb} GB RAM", ram_level),
        (" / ", None),
        (f"{disk_limit} GB свободно", disk_level),
        (". Установка не блокируется.", None),
    ]
    return overall, line1, segments


def fit_attr(level):
    return {"ok": a_online, "warn": a_warn, "fail": a_error}.get(level, a_gray)()


def draw_segments(scr, y, x, segments, width):
    """Рисует строку разноцветными кусками; None = серый, accent = жёлтый."""
    for text, level in segments:
        if x >= width - 1:
            break
        if level is None:
            attr = a_gray()
        elif level == "accent":
            attr = a_accent()
        else:
            attr = fit_attr(level)
        scr.addnstr(y, x, text, width - 1 - x, attr)
        x += len(text)


def draw_fit(scr, y, fit, width):
    """Строка «Внимание/достаточно» + построчная раскраска железа."""
    level, line1, segments = fit
    attr = a_warn() if level in ("warn", "fail") else fit_attr(level)
    scr.addnstr(y, 0, "  " + line1[: width - 3], width - 1, attr)
    if segments:
        draw_segments(scr, y + 1, 2, segments, width)


def draw(scr, sel, msg, ip, state, failed, checked, facts, countdown=None, catalog=None,
         fit=None, disk_blocked=False):
    scr.erase()
    h, w = scr.getmaxyx()

    def line(y, text, attr=0):
        if 0 <= y < h:
            scr.addnstr(y, 0, text[: w - 1], w - 1, attr)

    line(0, "=" * w, a_accent())
    line(1, "=== Proxmox Samohosting Edition v2.0 (https://autoinstaller.samohosting.ru) ===",
         a_accent())
    line(2, "=" * w, a_accent())

    items = menu_items(disk_blocked)
    for i, (_, label) in enumerate(items):
        y = 4 + i
        prefix = "  > " if i == sel else "    "
        if i == sel:
            attr = a_selected()
        elif state not in ("online", "partial") and items[i][0] != "shell":
            attr = a_gray()
        else:
            attr = a_white()
        line(y, prefix + label, attr)

    if disk_blocked:
        required_disk = recommended_disk_required_gb(featured_preset(), catalog)
        current_disk = facts[6] if len(facts) > 6 else 0
        line(9, "  Автоустановка набора недоступна из-за размера диска.", a_error())
        line(10, f"  Нужно не менее {required_disk} GB, диск системы: "
                 f"{current_disk} GB.", a_error())
        line(11, "  Установите приложения вручную в пункте 2.", a_warn())
    if countdown is not None and not disk_blocked:
        name = featured_preset().get("name", "")
        line(9, f"  Через {countdown} с начнётся установка «{name}».", a_accent())
        line(10, "  Любая клавиша отменяет автозапуск.", a_accent())

    text = STATE_TEXT.get(state, "проверка...")
    if state == "partial" and failed:
        text += ": " + ", ".join(failed)
    cpu, mem_total, mem_avail, storage_name, disk_total, disk_free = facts[:6]
    stamp = time.strftime("%H:%M:%S", time.localtime(checked)) if checked else "-"
    short_state = {
        "online": "ок", "partial": "частично", "proxy_fail": "прокси",
        "local": "локальная", "offline": "нет", None: "проверка",
    }.get(state, str(state))
    total_apps = ((catalog or {}).get("stats") or {}).get("apps") \
        or len((catalog or {}).get("apps") or [])
    catalog_ok = catalog is not None and state in ("online", "partial")
    catalog_text = "ок" if catalog_ok else "проблема"
    draw_segments(scr, h - 4, 0, [
        ("  Сеть: ", None),
        (short_state, None if state == "online" else "fail"),
        ("   |   Каталог: ", None),
        (catalog_text, None if catalog_ok else "fail"),
        (f"   |   {stamp}   R - повторить", None),
    ], w)
    checking = state is None and not checked
    if checking:
        check_msg = "  Идёт проверка сети и каталога приложений…"
        check_x = max(2, (w - len(check_msg)) // 2)
        if 0 <= h - 8 < h:
            scr.addnstr(h - 8, check_x, check_msg, w - check_x - 1, a_accent())
    if fit and not checking:
        if disk_blocked:
            level, line1, segments = fit
            if segments:
                fixed = list(segments)
                text_last, lvl_last = fixed[-1]
                if "Установка не блокируется" in text_last:
                    fixed[-1] = (" Автоустановка недоступна.", lvl_last)
                fit = (level, line1, fixed)
        draw_fit(scr, h - 8, fit, w)
    line(h - 3, f"  Хост {ip}   |   Прокси: "
                f"{redact_proxy(PROXY) or 'нет'} (P)", a_gray())

    if msg:
        # Сообщения об отмене могут быть длиннее одного экрана шириной 80.
        msg_text = msg[: max(0, w - 4)]
        msg_x = max(2, (w - len(msg_text)) // 2)
        scr.addnstr(h - 10, msg_x, msg_text, w - 1 - msg_x, a_accent())
    line(h - 1, "  Стрелки: выбрать/открыть - Enter, прокси - P, "
                "консоль - Ctrl+Alt+F2", a_gray())
    scr.refresh()


def proxy_dialog(scr):
    """Диалог прокси: остаётся открытым при ошибке, текст можно править.

    Возвращает: строку — сохранить, "" — отключить, None — отмена.
    """
    h, w = scr.getmaxyx()
    buf = list(PROXY)          # текущее значение можно отредактировать
    error = ""
    curses.curs_set(1)
    scr.timeout(-1)
    try:
        while True:
            text = "".join(buf)
            scr.move(h - 7, 0)
            scr.clrtoeol()
            scr.addnstr(h - 7, 0,
                        "  Прокси: socks5h://host:port или http://host:port", w - 1,
                        a_accent())
            scr.move(h - 6, 0)
            scr.clrtoeol()
            scr.addnstr(h - 6, 2, text[: w - 3], w - 3, a_white() | curses.A_BOLD)
            scr.move(h - 5, 2)
            scr.clrtoeol()
            if error:
                scr.addnstr(h - 5, 2, error, w - 3, a_accent())
            else:
                scr.addnstr(h - 5, 2,
                            "Enter - сохранить   Esc - отмена   пусто + Enter - отключить",
                            w - 3, a_gray())
            scr.move(h - 6, min(2 + len(text), w - 2))
            scr.refresh()

            ch = scr.getch()
            if ch in (10, 13, curses.KEY_ENTER):
                value = text.strip()
                if not value:
                    return ""
                if http_ok(CHECKS[0][1], value, attempts=1, timeout=10):
                    return value
                error = "Прокси недоступен. Проверь адрес: Enter - ещё раз, Esc - отмена."
                continue
            if ch == 27:
                return None
            if ch in (curses.KEY_BACKSPACE, 127, 8):
                if buf:
                    buf.pop()
                error = ""
                continue
            if ch == curses.KEY_RESIZE:
                h, w = scr.getmaxyx()
                continue
            if 32 <= ch <= 0x10FFFF and len(buf) < 200:
                buf.append(chr(ch))
                error = ""
    finally:
        scr.timeout(300)
        curses.curs_set(0)


ANSI_LOG_RE = re.compile(
    r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]")
SPINNER_PREFIX_RE = re.compile(
    r"^[\s\u2800-\u28ff\u2714\u2716\u2705\u274c\u23f3\u231b\ufe0f•·]+")


def install_entries(preset, state):
    entries = list((state or {}).get("apps") or [])
    if entries:
        return entries
    return [{"id": app, "status": "queued", "message": ""}
            for app in (preset.get("apps") or [])]


def tail_log_lines(app_id: str, max_lines: int = 12) -> list[str]:
    """Чистит ANSI/спиннеры и возвращает последние осмысленные строки лога."""
    path = os.path.join(LOG_DIR, f"{app_id}.log")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    text = ANSI_LOG_RE.sub("", text)
    lines = []
    for raw in re.split(r"[\r\n]+", text):
        line = raw.translate(str.maketrans("", "", "\x00-\x08\x0b\x0c\x0e-\x1f"))
        line = SPINNER_PREFIX_RE.sub("", line).strip()
        if not line:
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    return lines[-max_lines:]


def draw_install_debug(scr, preset, catalog, state, idx, cancel_pending=False):
    scr.erase()
    h, w = scr.getmaxyx()

    def line(y, text, attr=0):
        if 0 <= y < h:
            scr.addnstr(y, 0, text[: w - 1], w - 1, attr)

    line(0, "=" * w, a_accent())
    line(1, BRAND, a_accent())
    line(2, "=" * w, a_accent())
    line(4, "  DEBUG: подробный лог установки", a_accent())

    entries = install_entries(preset, state)
    running = bool(state and state.get("running"))
    if not entries:
        line(5, "  Нет приложений для просмотра", a_gray())
        line(h - 2, "  D - обычный экран   Enter/Esc - в меню", a_gray())
        if cancel_pending:
            line(h - 3, "  Отмена установки… удаляю контейнер", a_warn())
        elif running:
            line(h - 3, "  [ Отменить установку ]  C — прервать и удалить CT", a_error())
        scr.refresh()
        return
    idx = max(0, min(idx, len(entries) - 1))
    entry = entries[idx]
    app_id = entry.get("id") or "?"
    app = app_by_id(catalog).get(app_id) or {}
    status = entry.get("status", "queued")
    labels = {"ok": "OK", "failed": "ОШИБКА", "running": "идёт",
              "skipped": "уже был", "queued": "ожидает",
              "unsupported": "пропущено", "cancelled": "ОТМЕНЕНО"}
    label = labels.get(status, status)
    if status == "running" and entry.get("progress"):
        label += f" {entry['progress']}%"
    attr = {"ok": a_online(), "failed": a_error(), "running": a_warn(),
            "unsupported": a_warn(), "cancelled": a_warn()}.get(status, a_white())
    name = app.get("name", app_id)
    line(5, f"  [{idx + 1}/{len(entries)}] {name} ({app_id}) — {label}", attr)
    if entry.get("message"):
        line(6, "  " + str(entry["message"])[: w - 4],
             a_error() if status == "failed" else a_gray())
    line(7, f"  Лог: {LOG_DIR}/{app_id}.log", a_gray())
    line(8, "-" * w, a_gray())

    max_log_lines = max(3, h - 13)
    logs = tail_log_lines(app_id, max_log_lines)
    y = 9
    if not logs:
        line(y, "  (лог пуст — вывод появится в процессе установки)", a_gray())
    else:
        for log_line in logs:
            if y >= h - 3:
                break
            low = log_line.lower()
            leak_attr = a_error() if any(
                marker in low for marker in ("error", "failed", "exit code",
                                             "ошибка", "not found", "denied")) \
                else a_white()
            line(y, "  " + log_line, leak_attr)
            y += 1
    if cancel_pending:
        line(h - 3, "  Отмена установки… удаляю текущий контейнер", a_warn())
    elif running:
        line(h - 3, "  [ Отменить установку ]  C — прервать и удалить текущий CT/VM", a_error())
    else:
        line(h - 3, "  [ Отменить установку ]  —  установка не запущена", a_gray())
    line(h - 2, "  Вверх/Вниз - приложение   D - обычный экран", a_gray())
    line(h - 1, "  Enter/Esc - в меню", a_gray())
    scr.refresh()


def draw_install(scr, preset, catalog, facts, state, cancel_pending=False):
    scr.erase()
    h, w = scr.getmaxyx()

    def line(y, text, attr=0):
        if 0 <= y < h:
            scr.addnstr(y, 0, text[: w - 1], w - 1, attr)

    line(0, "=" * w, a_accent())
    line(1, BRAND, a_accent())
    line(2, "=" * w, a_accent())
    line(4, "  Установка: " + preset.get("name", "?"), a_accent())

    apps_map = app_by_id(catalog)
    if state and state.get("name") and preset and state.get("name") != preset.get("name"):
        state = None  # старый state от другого запуска
    entries = (state or {}).get("apps") or [
        {"id": app, "status": "queued", "message": ""}
        for app in (preset.get("apps") or [])
    ]
    progress = int((state or {}).get("progress") or 0)
    bar_width = 24
    filled = progress * bar_width // 100
    bar = "[" + "#" * filled + "-" * (bar_width - filled) + f"] {progress:>3}%"
    running = bool((state or {}).get("running"))
    eta = (state or {}).get("eta_seconds") if running else None
    elapsed = state_elapsed(state) if state else None
    phase = next((entry.get("phase") for entry in entries
                  if entry.get("status") == "running"), "")
    if running:
        elapsed_txt = f"прошло {fmt_duration(elapsed)}" if elapsed is not None else "прошло 0с"
        timing = f"{elapsed_txt}   " + (f"~{fmt_duration(eta)}" if eta else "считаю секунды…")
    elif elapsed is not None:
        timing = f"всего {fmt_duration(elapsed)}"
    else:
        timing = ""
    line(5, f"  {bar}" + (f"   {timing}" if timing else ""), a_accent())
    if cancel_pending and running:
        line(6, "  Отмена установки… удаляю текущий контейнер", a_warn())
    elif phase and running:
        line(6, "  " + phase, a_warn())

    labels = {"ok": "OK", "failed": "ОШИБКА", "running": "идёт",
              "skipped": "уже был", "queued": "ожидает",
              "unsupported": "пропущено", "cancelled": "ОТМЕНЕНО"}
    y = 7
    for entry in entries:
        if y >= h - 5:
            break
        app = apps_map.get(entry["id"]) or {}
        name = app.get("name", entry["id"])
        status = entry.get("status", "queued")
        attr = {"ok": a_online(), "failed": a_error(), "running": a_warn(),
                "unsupported": a_warn(), "cancelled": a_warn()}.get(status, a_gray())
        label = labels.get(status, status)
        if status == "running" and entry.get("progress"):
            label += f" {entry['progress']}%"
        ip = str(entry.get("ip") or "").strip()
        port = entry.get("port")
        if ip and port:
            ip = f"{ip}:{port}"
        if ip and status in ("ok", "skipped"):
            text = f"{name[:24]:<24} {label:<10} {ip}"
        else:
            text = f"{name[:24]:<24} {label}"
        if entry.get("message") and status == "failed":
            text += "  " + entry["message"][: max(0, w - len(text) - 6)]
        line(y, "  " + text, attr)
        y += 1

    if state and not state.get("running"):
        summary = state.get("summary") or {}
        links = state.get("links") or {}
        cancelled = bool(state.get("cancelled"))
        finished = ("Домашняя лаборатория" in (state.get("name") or "")
                    and not summary.get("failed") and not cancelled)
        total = f"  (за {fmt_duration(elapsed)})" if elapsed is not None else ""
        headline = ("  Установка отменена пользователем." if cancelled
                    else ("  Ваша домашняя лаборатория готова!" if finished
                          else "  Установка завершена."))
        line(h - 8, headline + total, a_warn() if cancelled else a_accent())
        if links.get("dashboard"):
            line(h - 7, f"  Ваш дашборд: {links['dashboard']}", a_online())
        if links.get("proxmox"):
            line(h - 6, f"  Ваш Proxmox: {links['proxmox']}", a_online())
        line(h - 4, f"  Итог: установлено {summary.get('ok', 0)}, "
                    f"уже было {summary.get('skipped', 0)}, "
                    f"с ошибкой {summary.get('failed', 0)}, "
                    f"отменено {summary.get('cancelled', 0)}, "
                    f"пропущено {summary.get('unsupported', 0)}", a_accent())
        if cancelled:
            line(h - 5, "  Текущий контейнер удалён; завершённые приложения сохранены.", a_gray())
            line(h - 3, "  Для новой попытки выберите установку в главном меню.", a_warn())
        elif summary.get("unsupported"):
            names = [entry["id"] for entry in entries
                     if entry.get("status") == "unsupported"]
            line(h - 5, "  Пропущены: " + ", ".join(names)[: w - 20], a_warn())
        elif state.get("credentials"):
            line(h - 5, "  Пароли, IP-адреса и порты: раздел на дашборде (nextExplorer)", a_gray())
        if summary.get("failed") and not cancelled:
            line(h - 3, "  Повторите установку из главного меню.", a_warn())
            line(h - 2, "  Обсудить ошибки: https://forum.samohosting.ru", a_warn())
    elif cancel_pending:
        line(h - 4, "  Отмена установки… удаляю текущий контейнер", a_warn())
    else:
        line(h - 4, "  Установка идёт…", a_warn())
    line(h - 1, "  Esc - вернуться в меню   D - подробный лог", a_gray())
    scr.refresh()


def main():
    global PROXY, PRESETS, PRESETS_STATUS, CATALOG_TOTAL
    # Старый state от предыдущего процесса не должен выглядеть как живой UI,
    # пока идёт инициализация (особенно при рестарте сервиса/автотесте).
    try:
        os.remove(STATE_FILE)
    except OSError:
        pass
    os.environ.setdefault("TERM", "linux")
    scr = curses.initscr()
    curses.noecho()
    curses.cbreak()
    scr.keypad(True)
    curses.curs_set(0)
    init_colors()
    scr.timeout(300)

    results = queue.Queue()
    presets_results = queue.Queue()
    catalog = load_catalog()
    CATALOG_TOTAL = (((catalog or {}).get("stats") or {}).get("apps")
                     or len((catalog or {}).get("apps") or []))
    screen = "main"
    main_sel, preset_sel, cat_sel, app_sel = 0, 0, 0, 0
    preset_scroll, cat_scroll, app_scroll = 0, 0, 0
    selected = set()
    selection_origin = "manual"
    selection_back = "apps"
    sel_sel, sel_scroll = 0, 0
    search_query = ""
    search_sel, search_scroll = 0, 0
    search_back = "categories"
    last_countdown = None
    current_preset = None
    current_group = None
    install_preset = None
    install_debug = False
    install_debug_idx = 0
    cancel_requested = False
    initial = running_install_state()
    if initial:
        # При повторном/ручном запуске TUI показываем прогресс идущей установки.
        install_preset = install_preset_from_state(initial)
        screen = "install"
    autostart_cancelled = False
    autostart_deadline = None
    msg = ""
    ip = host_ip()
    facts = host_facts()
    state, failed, checked = None, [], 0.0
    running = False
    presets_running = False

    def start_probe():
        nonlocal running
        if not running:
            running = True
            Prober(results).start()

    def start_presets():
        nonlocal presets_running
        if not presets_running:
            presets_running = True
            PresetsLoader(presets_results).start()

    def move(index, delta, size):
        return 0 if size <= 0 else max(0, min(index + delta, size - 1))

    def switch_to_running_install():
        """Если установка уже идёт — вернуть пользователя на её экран."""
        nonlocal screen, install_preset, install_debug
        state = running_install_state()
        if not state:
            return False
        install_preset = install_preset_from_state(state)
        install_debug = False
        screen = "install"
        return True

    def start_install(preset):
        """Запустить установку или показать уже выполняющуюся."""
        nonlocal screen, install_preset, install_debug
        if switch_to_running_install():
            return True
        if _launch_pending():
            install_preset = install_preset or preset
            install_debug = False
            screen = "install"
            return True
        install_preset = preset
        if launch_install(preset):
            install_debug = False
            screen = "install"
            return True
        return False

    def write_state(countdown=None):
        """Состояние для автотестов (devlab/ui-test.sh); best-effort, не мешает UI."""
        disk_blocked = disk_shortage_blocked(featured_preset(), catalog, facts)
        if screen == "main":
            fit_level = fit_verdict(featured_preset(), catalog, facts)[0] if main_sel == 0 else None
        elif screen in ("preset_detail", "categories", "apps", "search", "selected"):
            fit_level = fit_verdict({"apps": sorted(selected)}, catalog, facts)[0] if selected else None
        elif screen == "install":
            fit_level = fit_verdict(install_preset or featured_preset(), catalog, facts)[0]
        else:
            fit_level = None
        data = {
            "screen": screen,
            "menu": [label for _, label in menu_items(disk_blocked)],
            "menu_sel": main_sel,
            "preset_sel": preset_sel,
            "cat_sel": cat_sel,
            "app_sel": app_sel,
            "sel_sel": sel_sel,
            "selected_focus": ("install" if screen == "selected" and sel_sel >= len(selected)
                               else ("app" if screen == "selected" else None)),
            "query": search_query,
            "selected": sorted(selected),
            "selected_count": len(selected),
            "fit_level": fit_level,
            "net_state": state,
            "countdown": countdown if screen == "main" else None,
            "presets_status": PRESETS_STATUS,
            "presets_count": len(PRESETS),
            "debug_view": bool(screen == "install" and install_debug),
            "cancel_requested": bool(screen == "install" and cancel_requested),
            "disk_blocked": disk_blocked,
            "system_disk_gb": facts[6] if len(facts) > 6 else 0,
            "required_disk_gb": recommended_disk_required_gb(featured_preset(), catalog),
        }
        try:
            tmp = STATE_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False)
            os.replace(tmp, STATE_FILE)
        except OSError:
            pass

    start_probe()
    start_presets()
    try:
        while True:
            disk_blocked = disk_shortage_blocked(featured_preset(), catalog, facts)
            write_state(last_countdown)
            if screen == "main":
                countdown = None
                if (not disk_blocked and not autostart_cancelled
                        and state in ("online", "partial")):
                    if autostart_deadline is None:
                        autostart_deadline = time.time() + 10
                    countdown = max(0, int(math.ceil(autostart_deadline - time.time())))
                else:
                    autostart_deadline = None
                last_countdown = countdown
                fit = fit_verdict(featured_preset(), catalog, facts) if main_sel == 0 else None
                draw(scr, main_sel, msg, ip, state, failed, checked, facts, countdown,
                     catalog, fit, disk_blocked)
            elif screen == "preset_detail":
                apps_map = app_by_id(catalog)
                rows, unknown = [], 0
                for app_id in (current_preset or {}).get("apps", []):
                    app = apps_map.get(app_id)
                    mark = "[x]" if app_id in selected else "[ ]"
                    if app:
                        rows.append(f"{mark} {fmt_app(app)}")
                    else:
                        unknown += 1
                        rows.append(f"{mark} {app_id}  [нет в каталоге]")
                detail = f"Выбрано {len(selected)} из {len(rows)}"
                if unknown:
                    detail += f", {unknown} нет в каталоге"
                if not catalog:
                    detail = "Каталог не загружен: /var/lib/samohosting_installer/catalog.json"
                fit = fit_verdict({"apps": sorted(selected)}, catalog, facts)
                app_scroll = draw_browser(
                    scr, f"{(current_preset or {}).get('name', '?')} | выбрано: {len(selected)}",
                    rows, app_sel, app_scroll,
                    "Enter - выбрать/снять   Tab - к установке", detail, fit,
                )
            elif screen == "categories":
                groups = catalog_groups(catalog)
                rows = [f"{group.get('name', group.get('id'))} ({group.get('apps', 0)})"
                        for group in groups]
                detail = "" if catalog else \
                    "Каталог не загружен: /var/lib/samohosting_installer/catalog.json"
                fit = fit_verdict({"apps": sorted(selected)}, catalog, facts) if selected else None
                cat_scroll = draw_browser(
                    scr, "Категории", rows, cat_sel, cat_scroll,
                    "Enter - открыть   / - поиск   Tab - к установке", detail, fit,
                    selection_line(catalog, selected),
                )
            elif screen == "apps":
                group_apps = apps_in_group(catalog, current_group)
                rows = []
                for app in group_apps:
                    mark = "[x]" if app["id"] in selected else "[ ]"
                    rows.append(f"{mark} {fmt_app(app)}")
                title = next((group.get("name", current_group)
                              for group in catalog_groups(catalog)
                              if group.get("id") == current_group), current_group or "?")
                fit = fit_verdict({"apps": sorted(selected)}, catalog, facts) if selected else None
                app_scroll = draw_browser(
                    scr, f"{title} ({len(rows)}) | выбрано: {len(selected)}",
                    rows, app_sel, app_scroll,
                    "Enter - выбрать/снять   Tab - к установке   / - поиск",
                    "", fit, selection_line(catalog, selected),
                )
            elif screen == "search":
                found = search_apps(catalog, search_query)
                rows = []
                for app in found:
                    mark = "[x]" if app["id"] in selected else "[ ]"
                    rows.append(f"{mark} {fmt_app(app)}")
                fit = fit_verdict({"apps": sorted(selected)}, catalog, facts) if selected else None
                search_scroll = draw_browser(
                    scr, f"Поиск: {search_query or '—'} ({len(rows)})",
                    rows, search_sel, search_scroll,
                    "Enter - выбрать/снять   Tab - к установке",
                    "" if found else "Введите название приложения",
                    fit, selection_line(catalog, selected),
                )
            elif screen == "selected":
                apps_map = app_by_id(catalog)
                apps_sorted = sorted(selected)
                rows = []
                for app_id in apps_sorted:
                    app = apps_map.get(app_id)
                    rows.append(fmt_app(app) if app else f"{app_id}  [нет в каталоге]")
                rows.append("[ Установить ]")
                fit = fit_verdict({"apps": apps_sorted}, catalog, facts)
                sel_scroll = draw_browser(
                    scr, f"Выбранное ({len(apps_sorted)})", rows, sel_sel, sel_scroll,
                    "Стрелки - выбор   Enter - установить / убрать",
                    "Режим: " + ("пресет" if selection_origin == "preset" else "ручной выбор")
                    + ". Проверьте состав.", fit,
                )
            elif screen == "install":
                install_state = load_install_state()
                if (install_state and install_state.get("running")
                        and not engine_alive(install_state)):
                    install_state = dict(install_state)
                    install_state["running"] = False
                if cancel_requested and not (install_state and install_state.get("running")):
                    cancelled = bool(install_state and install_state.get("cancelled"))
                    msg = ("Установка отменена пользователем. Текущий контейнер удалён."
                           if cancelled else "Установка остановлена.")
                    try:
                        os.remove(CANCEL_FILE)
                    except OSError:
                        pass
                    cancel_requested = False
                    install_debug = False
                    install_preset = None
                    screen = "main"
                    continue
                current_install_preset = install_preset or featured_preset()
                if (install_state and install_state.get("name")
                        and install_state.get("name") != current_install_preset.get("name")):
                    # Старый state от другого запуска не показываем и в debug.
                    debug_state = None
                else:
                    debug_state = install_state
                if install_debug:
                    draw_install_debug(scr, current_install_preset, catalog,
                                       debug_state, install_debug_idx,
                                       cancel_pending=cancel_requested)
                else:
                    draw_install(scr, current_install_preset, catalog, facts,
                                 install_state, cancel_pending=cancel_requested)

            ch = scr.getch()

            try:
                state, failed, checked = results.get_nowait()
                running = False
                if state in ("online", "partial") and "Нужен интернет" in msg:
                    msg = ""
            except queue.Empty:
                pass

            try:
                PRESETS_STATUS, PRESETS = presets_results.get_nowait()
                presets_running = False
            except queue.Empty:
                pass

            if not running and time.time() - checked > PROBE_EVERY:
                start_probe()

            if screen == "main" and countdown is not None and countdown <= 0:
                start_install(featured_preset())
                autostart_cancelled = True
                autostart_deadline = None

            if ch == -1:
                continue

            if screen == "main":
                autostart_cancelled = True
                autostart_deadline = None
                if ch in (curses.KEY_UP, ord("k")):
                    main_sel = (main_sel - 1) % len(menu_items())
                    msg = ""
                elif ch in (curses.KEY_DOWN, ord("j")):
                    main_sel = (main_sel + 1) % len(menu_items())
                    msg = ""
                elif ch in (ord("r"), ord("R")):
                    msg = ""
                    facts = host_facts()
                    catalog = load_catalog()
                    CATALOG_TOTAL = (((catalog or {}).get("stats") or {}).get("apps")
                                     or len((catalog or {}).get("apps") or []))
                    start_probe()
                    start_presets()
                elif ch in (ord("p"), ord("P")):
                    value = proxy_dialog(scr)
                    if value is None:
                        msg = "Настройка прокси отменена"
                    elif value == "":
                        PROXY = ""
                        try:
                            os.remove(PROXY_FILE)
                        except OSError:
                            pass
                        msg = "Прокси отключён"
                        start_probe()
                    else:
                        PROXY = value
                        try:
                            save_proxy(value)
                        except OSError as exc:
                            msg = f"Не удалось сохранить прокси: {exc}"
                        else:
                            msg = "Прокси сохранён"
                            start_probe()
                elif ch in (10, 13, curses.KEY_ENTER):
                    key = menu_items()[main_sel][0]
                    if key == "shell":
                        break
                    if state == "proxy_fail":
                        msg = "Прокси не отвечает. P - изменить, R - повторить."
                    elif state not in ("online", "partial"):
                        msg = "Нужен интернет: каталог загружается с GitHub. R - повторить."
                    elif state == "partial":
                        msg = "Нет доступа: " + ", ".join(failed) + ". Установка может не пройти."
                    elif key == "featured":
                        if disk_blocked:
                            msg = ("Недоступно из-за размера диска. "
                                   "Установите приложения вручную в пункте 2.")
                        else:
                            current_preset = featured_preset()
                            selected = set(current_preset.get("apps") or [])
                            selection_origin = "preset"
                            selection_back = "preset_detail"
                            app_sel = 0
                            app_scroll = 0
                            screen = "preset_detail"
                    elif key == "catalog":
                        if selection_origin != "manual":
                            selected = set()
                        selection_origin = "manual"
                        selection_back = "apps"
                        cat_sel = 0
                        cat_scroll = 0
                        screen = "categories"
                elif ch in (ord("q"), 27):
                    msg = "Выход - только через пункт «Выйти в консоль (логин Proxmox VE)»"

            elif screen == "preset_detail":
                count = len((current_preset or {}).get("apps", []))
                if ch == curses.KEY_UP:
                    app_sel = move(app_sel, -1, count)
                elif ch == curses.KEY_DOWN:
                    app_sel = move(app_sel, 1, count)
                elif ch == curses.KEY_PPAGE:
                    app_sel = move(app_sel, -10, count)
                elif ch == curses.KEY_NPAGE:
                    app_sel = move(app_sel, 10, count)
                elif ch in (10, 13, curses.KEY_ENTER) and current_preset:
                    apps = current_preset.get("apps") or []
                    if 0 <= app_sel < len(apps):
                        selected.symmetric_difference_update({apps[app_sel]})
                elif ch == 9 and selected:
                    selection_back = "preset_detail"
                    sel_sel = len(selected)
                    sel_scroll = 0
                    screen = "selected"
                elif ch in (ord("q"), 27):
                    screen = "main"

            elif screen == "categories":
                groups = catalog_groups(catalog)
                if ch == curses.KEY_UP:
                    cat_sel = move(cat_sel, -1, len(groups))
                elif ch == curses.KEY_DOWN:
                    cat_sel = move(cat_sel, 1, len(groups))
                elif ch in (10, 13, curses.KEY_ENTER) and groups:
                    current_group = groups[cat_sel].get("id")
                    app_sel = 0
                    app_scroll = 0
                    screen = "apps"
                elif ch == 9 and selected:
                    selection_back = "categories"
                    sel_sel = len(selected)
                    sel_scroll = 0
                    screen = "selected"
                elif ch == ord("/"):
                    search_query = ""
                    search_sel = search_scroll = 0
                    search_back = "categories"
                    screen = "search"
                elif 33 <= ch <= 126:
                    search_query = chr(ch)
                    search_sel = search_scroll = 0
                    search_back = "categories"
                    screen = "search"
                elif ch in (ord("q"), 27):
                    screen = "main"

            elif screen == "apps":
                group_apps = apps_in_group(catalog, current_group)
                count = len(group_apps)
                if ch == curses.KEY_UP:
                    app_sel = move(app_sel, -1, count)
                elif ch == curses.KEY_DOWN:
                    app_sel = move(app_sel, 1, count)
                elif ch == curses.KEY_PPAGE:
                    app_sel = move(app_sel, -10, count)
                elif ch == curses.KEY_NPAGE:
                    app_sel = move(app_sel, 10, count)
                elif ch in (10, 13, curses.KEY_ENTER) and group_apps:
                    selected.symmetric_difference_update({group_apps[app_sel]["id"]})
                elif ch == ord("/"):
                    search_query = ""
                    search_sel = search_scroll = 0
                    search_back = "apps"
                    screen = "search"
                elif 33 <= ch <= 126:
                    search_query = chr(ch)
                    search_sel = search_scroll = 0
                    search_back = "apps"
                    screen = "search"
                elif ch == 9 and selected:
                    selection_back = "apps"
                    sel_sel = len(selected)
                    sel_scroll = 0
                    screen = "selected"
                elif ch in (ord("q"), 27):
                    screen = "categories"

            elif screen == "search":
                found = search_apps(catalog, search_query)
                count = len(found)
                if ch == curses.KEY_UP:
                    search_sel = move(search_sel, -1, count)
                elif ch == curses.KEY_DOWN:
                    search_sel = move(search_sel, 1, count)
                elif ch == curses.KEY_PPAGE:
                    search_sel = move(search_sel, -10, count)
                elif ch == curses.KEY_NPAGE:
                    search_sel = move(search_sel, 10, count)
                elif ch in (10, 13, curses.KEY_ENTER) and found:
                    selected.symmetric_difference_update({found[search_sel]["id"]})
                elif ch == 9 and selected:
                    selection_back = "search"
                    sel_sel = len(selected)
                    sel_scroll = 0
                    screen = "selected"
                elif ch in (curses.KEY_BACKSPACE, 127, 8):
                    search_query = search_query[:-1]
                    search_sel = search_scroll = 0
                elif ch == 27:
                    screen = search_back
                elif 32 <= ch <= 0x10FFFF:
                    search_query += chr(ch)
                    search_sel = search_scroll = 0

            elif screen == "selected":
                apps_sorted = sorted(selected)
                count = len(apps_sorted) + 1  # приложения + кнопка «Установить»
                sel_sel = min(sel_sel, count - 1)
                if ch in (curses.KEY_UP, ord("k")):
                    sel_sel = move(sel_sel, -1, count)
                elif ch in (curses.KEY_DOWN, ord("j")):
                    sel_sel = move(sel_sel, 1, count)
                elif ch == curses.KEY_PPAGE:
                    sel_sel = move(sel_sel, -10, count)
                elif ch == curses.KEY_NPAGE:
                    sel_sel = move(sel_sel, 10, count)
                elif ch in (10, 13, curses.KEY_ENTER):
                    if sel_sel >= len(apps_sorted):
                        if selected:
                            if selection_origin == "preset" and current_preset:
                                name = current_preset.get("name", "Пресет")
                                if set(selected) != set(current_preset.get("apps") or []):
                                    name += " (изменён)"
                            else:
                                name = "Ручной выбор приложений"
                            start_install({"name": name, "apps": sorted(selected)})
                    else:
                        selected.discard(apps_sorted[sel_sel])
                        sel_sel = min(sel_sel, len(selected))
                elif ch in (ord("q"), 27):
                    screen = selection_back

            elif screen == "install":
                if cancel_requested:
                    continue
                if ch in (ord("d"), ord("D")):
                    install_debug = not install_debug
                    if install_debug:
                        st = load_install_state() or {}
                        preset = install_preset or featured_preset()
                        if st.get("name") and st.get("name") != preset.get("name"):
                            st = {}
                        entries = install_entries(preset, st)
                        target = st.get("current") or next(
                            (e.get("id") for e in entries
                             if e.get("status") in ("running", "failed")), None)
                        ids = [e.get("id") for e in entries]
                        install_debug_idx = ids.index(target) if target in ids else 0
                elif install_debug and ch in (ord("c"), ord("C")):
                    st = load_install_state() or {}
                    if st.get("running") and engine_alive(st):
                        if request_install_cancel():
                            cancel_requested = True
                        else:
                            msg = "Не удалось запросить отмену установки"
                    else:
                        msg = "Установка уже не выполняется"
                elif install_debug and ch in (curses.KEY_UP, ord("k")):
                    st = load_install_state() or {}
                    preset = install_preset or featured_preset()
                    if st.get("name") and st.get("name") != preset.get("name"):
                        st = {}
                    entries = install_entries(preset, st)
                    install_debug_idx = move(install_debug_idx, -1, len(entries))
                elif install_debug and ch in (curses.KEY_DOWN, ord("j")):
                    st = load_install_state() or {}
                    preset = install_preset or featured_preset()
                    if st.get("name") and st.get("name") != preset.get("name"):
                        st = {}
                    entries = install_entries(preset, st)
                    install_debug_idx = move(install_debug_idx, 1, len(entries))
                elif ch in (10, 13, curses.KEY_ENTER, ord("q"), 27):
                    install_debug = False
                    screen = "main"
    finally:
        curses.endwin()
    # Возвращаем getty на tty1 только когда TUI был запущен systemd-сервисом
    # (ручной запуск из SSH/Web Shell не должен трогать tty1/сервис).
    if os.environ.get("SELFHOST_SERVICE") == "1":
        subprocess.run(["systemctl", "start", "getty@tty1.service"], check=False)


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "--refresh-and-launch":
            sys.exit(refresh_and_launch(sys.argv[2:]))
        main()
    except Exception:
        import traceback
        with open("/var/log/selfhost-tui.log", "a") as _log:
            traceback.print_exc(file=_log)
        raise
