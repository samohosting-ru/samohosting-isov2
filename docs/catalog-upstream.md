# Каталог upstream: что реально даёт Community Scripts

Рабочий документ. Отвечает на вопрос: какие данные о приложениях доступны, есть ли категории,
и как из этого построить меню wizard. Проверено 2026‑12‑13 на `community-scripts/ProxmoxVE`
@ `bbbcf06` (main).

## 1. Что лежит в репозитории

| Путь | Содержимое | Количество |
|---|---|---|
| `ct/` | LXC-скрипты (то, что пользователь запускает на хосте) | 743 |
| `vm/` | VM-скрипты | 23 |
| `install/` | то, что ставится внутри контейнера | 729 |
| `tools/` | обслуживание хоста, passthrough, copy-data | — |

В `ct/` есть не только приложения, но и служебные скрипты (`clean-lxcs`, `add-tailscale-lxc`,
шаблоны ОС). Их нельзя показывать как «приложения для установки» — нужен фильтр.

## 2. Что есть в самих скриптах

Каждый `ct/*.sh` — обычный bash со статическими значениями по умолчанию:

```bash
APP="Adguard"
var_tags="${var_tags:-adblock}"
var_cpu="${var_cpu:-1}"
var_ram="${var_ram:-512}"
var_disk="${var_disk:-2}"
var_version="${var_version:-13}"
```

| Поле | Наличие | Примечание |
|---|---|---|
| имя приложения (`APP`) | везде | не всегда совпадает со слагом файла |
| `var_tags` | **737 из 743** | главный встроенный сигнал для группировки |
| ресурсы `var_cpu` / `var_ram` / `var_disk` | ~770 вхождений | значения по умолчанию; часть зависит от выбранной ОС (Debian/Alpine) |
| `var_os`, `var_version` | ~700 | какие шаблоны тянуть |
| Source / Author / License | везде | ссылки на апстрим |
| описание, лого, порт, категория | **нет** | по README: «Application metadata — name, description, logo, tags — is managed on the website» |

Частые теги (по 743 скриптам): `media` 64, `monitoring` 46, `ai` 42, `network` 39,
`database` 33, `arr` 33, `automation` 31, `os` 27, `notes` 25, `music` 17, `proxy` 16,
`downloader` 14, `security` 13, `finance` 13, `analytics` 13, `smarthome` 12, `backup` 12.

## 3. Метаданные сайта

На сайте (`community-scripts.org`) для каждого приложения есть JSON:

```
name, slug, categories[], type (ct/vm), updateable, privileged, interface_port,
documentation, website, logo, config_path, description, notes[],
install_methods[].resources {cpu, ram, hdd, os, version},
default_credentials
```

Категорий — **26**, с `id`, `name`, `description`, `icon`, `sort_order`:

1 Proxmox & Virtualization · 2 Operating Systems · 3 Containers & Docker ·
4 Network & Firewall · 5 Adblock & DNS · 6 Authentication & Security ·
7 Backup & Recovery · 8 Databases · 9 Monitoring & Analytics · 10 Dashboards & Frontends ·
11 Files & Downloads · 12 Documents & Notes · 13 Media & Streaming · 14 *Arr Suite ·
15 NVR & Cameras · 16 IoT & Smart Home · 17 ZigBee/Z-Wave/Matter · 18 MQTT & Messaging ·
19 Automation & Scheduling · 20 AI / Coding & Dev-Tools · 21 Webservers & Proxies ·
22 Bots & ChatOps · 23 Finance & Budgeting · 24 Gaming & Leisure · 25 Business & ERP ·
0 Miscellaneous.

Проблема: **этих данных нет в репозитории скриптов**, а публичные зеркала отстают:

| Источник | Состояние | Приложений |
|---|---|---|
| `ProxmoxVE-Frontend-Archive` | archived, последний push 2026‑03‑12 | 487 |
| `ProxmoxVE-Local` | активен, последний push 2026‑10‑05 | 408 |
| скриптов в `ProxmoxVE` сегодня | — | 766 (ct+vm) |

Пересечение: **341 из 766 (45%)** приложений имеют метаданные, **425 — нет**
(например `2fauth`, `9router`, `activepieces`, `affine`, `aiostreams`).
Обратная ситуация тоже есть: в JSON остались приложения, которых уже нет в скриптах.

Ресурсы в метаданных тоже расходятся со скриптами: `immich` в JSON — 4 CPU / 4096 MB,
в `ct/immich.sh` — 4 CPU / **6144 MB**. Источник истины — скрипт, метаданные только
для описания, лого, порта и категории.

## 4. Вывод для каталога

1. **База каталога — репозиторий скриптов**, а не сайт. Слаг, тип (ct/vm), ресурсы,
   теги, путь установщика берём из `ct/`+`vm/`.
2. **Обогащение — опционально** из JSON сайта (описание, лого, порт, документация),
   по слагу; чего нет — поля пустые, UI показывает «~» и `estimated`.
3. **Группировка — наша**, на основе `var_tags` + таблицы соответствия
   «26 категорий сайта → 10–11 групп меню». Незнакомое — в «Другое», не теряется.
4. **Фильтр служебных скриптов**: `clean-*`, `add-*`, `cron-*`, `*-vm` для голых ОС
   (debian/alpine/ubuntu и т.п.) не показываем как приложения.
5. **Пины**: каталог фиксируется на коммит (`bbbcf06`), обновление — осознанный bump.

### 4.1 Предлагаемое соответствие категорий группам меню

| Группа меню | Категории сайта / теги |
|---|---|
| Медиа | 13 Media, 14 *Arr, 24 Gaming; теги `media`, `music`, `streaming` |
| Файлы и бэкап | 7 Backup, 11 Files & Downloads; теги `files`, `backup`, `sync` |
| Фото | тег `photos` (в сайтовых категориях отдельной нет: `immich`, `photoprism`) |
| Дом | 16 IoT, 17 ZigBee/Z-Wave, 18 MQTT, 19 Automation; тег `smarthome` |
| Сеть и DNS | 4 Network, 5 Adblock & DNS, 21 Webservers & Proxies; теги `network`, `proxy` |
| Разработка | 3 Containers, 8 Databases, 20 AI/Dev; теги `database`, `git`, `docker`, `ai` |
| Мониторинг | 9 Monitoring & Analytics; теги `monitoring`, `analytics` |
| Безопасность | 6 Authentication, 15 NVR; теги `security` |
| Продуктивность | 10 Dashboards, 12 Documents, 22 Bots, 23 Finance, 25 Business |
| Инфраструктура | 1 Proxmox, 2 OS — предлагается добавить 11‑ю группу (в PROJECT_DESCRIPTION её нет) |
| Другое | 0 Miscellaneous и всё, что не смапилось |

## 5. Пресеты (черновик)

Слаги проверены по `ct/`/`vm/`:

| Пресет | Состав |
|---|---|
| Домашняя лаборатория | `adguard`, `immich`, `jellyfin`, `uptimekuma` + дашборд `homepage` |
| Медиа-сервер | `jellyfin`, `sonarr`, `radarr`, `prowlarr`, `bazarr`, `qbittorrent`, `jellyseerr` |
| Разработчик | `forgejo`, `coder`, `postgresql`, `grafana` |

Замечания: `filebrowser` из PROJECT_DESCRIPTION в upstream больше нет (есть `fileflows`);
`code-server` называется `coder`. Пресеты всё равно живут в `catalog/presets/*.yaml`,
проверяются на снапшоте при сборке и не ломают установку, если слаг исчез.

## 6. Что делать дальше

1. `catalog/discover`: обход `ct/`+`vm/`, извлечение `APP`, `var_tags`, ресурсов,
   фильтрация служебных скриптов.
2. `catalog/enrich`: подмешать JSON сайта по слагу (best-effort, без обязательной сети).
3. `catalog/group`: теги → группы по таблице выше; всё непокрытое — «Другое».
4. `snapshot.json` + contract-тесты: количество, распределение, список «Другое»,
   стабильность слагов между двумя рефами.
5. Пресеты YAML + валидация на снапшоте.
