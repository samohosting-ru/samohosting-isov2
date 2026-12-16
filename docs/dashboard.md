# Дашборд Dashy: установка и генерация конфига

Документ описывает, как движок ставит Dashy и собирает для него готовый дашборд
с реальными адресами контейнеров.

## 1. Порядок установки

Dashy (как и `homepage`, `homarr`) всегда ставится **последним**:

```python
DASHBOARD_APPS = {"dashy", "homepage", "homarr"}
apps = [не-дашборды] + [дашборды]
```

Причина: к моменту установки уже известны IP всех контейнеров, и дашборд сразу
получает рабочие ссылки. В пресете Dashy тоже стоит последним.

## 2. Откуда берётся конфиг

Шаблон скачивается из репозитория samohosting:

```
https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/dashboard-config/conf.yml
```

URL переопределяется переменной `SELFHOST_DASHBOARD_CONF` (позже — параметром сборки).
Шаблон задаёт оформление, статические ссылки, группы и заготовки сервисов.

Главный `conf.yml` содержит блок `pages:` со ссылками на дополнительные страницы
Dashy (сейчас `path: /conf2.yml` — «#2 Уровень. Docker и Helper-Scripts»). Движок
забирает каждый локальный файл страницы из того же каталога репозитория
(`https://.../dashboard-config/conf2.yml`), применяет к его `sections` те же правила
подстановки адресов, что и к главной странице, и кладёт рядом с `conf.yml`.

## 3. Подстановка адресов

Движок собирает карту «приложение → URL» из `containers.json`
(`ctid`, `ip`, `url`), где порты берутся из `APP_PORTS`:

| Приложение | Порт |
|---|---|
| AdGuard | 3000 |
| Uptime Kuma | 3001 |
| Jellyfin | 8096 |
| Runtipi | 80 |
| Dockge | 5001 |
| qBittorrent | 8090 |
| Dashy | 4000 |

Правила переписывания:

1. `http://IP_ВАШЕГО_PROXMOX:8006/` → `https://<ip-хоста>:8006/`.
2. `http://localhost:<port>` → URL установленного приложения с этим портом.
3. `http://localhost/app-store/migrated/<id>` → прямой URL приложения `<id>`,
   если оно установлено отдельным контейнером; иначе — ссылка в магазин Runtipi:
   `http://<runtipi-ip>/app-store/migrated/<id>`. Слаги Runtipi нормализуются:
   `uptime-kuma` → приложение `uptimekuma`, `adguard-home` → `adguard`.
4. Незнакомый `localhost:<port>` тоже ведёт в магазин Runtipi (например,
   `1001` → `filebrowser-quantum`), чтобы пункт не пропадал из дашборда.
5. Ссылки на стеки Dockge остаются рабочими ссылками на Dockge:
   `/compose/samba` → страница стека Samba в Dockge.
6. Порт `1001` и старый `/compose/filebrowser` в шаблоне ведут на **nextExplorer**,
   если он установлен (в шаблоне там был файл-браузер).
7. Приложения, которых нет в шаблоне (Uptime Kuma, сам Dashy), добавляются в секцию
   **«Установленные приложения»**. Туда же добавляется пункт **SMB Share (сеть)**
   с адресом `smb://<ip>/smb_share`, если установлен SMB Share.
8. Для VM-приложений из каталога ссылка добавляется, если известен порт
   (`APP_PORTS`): Home Assistant OS `:8123`, OpenWrt/TrueNAS/Umbrel/ZimaOS `:80`,
   UniFi OS Server `https://…:11443`, Nextcloud/ownCloud VM `https://…:443`;
   IP берётся из qemu-guest-agent, иначе по MAC из `ip neigh`.

Ничего не удаляется: приложение, которое не установлено, ведёт в магазин Runtipi.

## 3.1. Порядок блоков и виджет Uptime Kuma по умолчанию

Шаблон `dashboard-config/conf.yml` задаёт порядок секций; блок «Мониторинги» стоит после
«Авторизация и пароли». Движок вставляет секцию **«Мониторинг сервисов»** с виджетом
`uptime-kuma` прямо перед «Мониторинги», а секцию «Установленные приложения» добавляет
последней:

```
… → AI → Виртуальные машины → Авторизация и пароли →
    Мониторинг сервисов (виджет Uptime Kuma) → Мониторинги →
    Уголок разработчика → Ваши Ссылки → Установленные приложения
```

Если Uptime Kuma установлена вместе с Dashy, движок сам создаёт для неё API-ключ:

- через socket.io в контейнере Uptime Kuma (`addAPIKey`, имя `Dashy dashboard`;
  старые ключи с тем же именем удаляются);
- ключ кэшируется в `/var/lib/samohosting_installer/kuma-api-key` (0600) и
  переиспользуется, если `/metrics` с ним отвечает 200;
- в `conf.yml` появляется:
  ```yaml
  - name: Мониторинг сервисов
    icon: fas fa-heartbeat
    displayData: { cols: 1, rows: 2 }
    widgets:
      - type: uptime-kuma
        useProxy: true
        updateInterval: 30
        options:
          url: http://<uptimekuma-ip>:3001/metrics
          apiKey: uk1_…
  ```
- если Uptime Kuma не установлена или ключ создать не удалось — секция не добавляется,
  в статусе появляется предупреждение.

## 4. Куда пишется и как применяется

```
/opt/dashy/user-data/conf.yml     внутри контейнера Dashy
/opt/dashy/user-data/conf2.yml    дополнительные страницы из pages[]
```

Порядок: `pct push` каждого файла (с fallback через stdin) → `systemctl restart dashy`.
Конфиг детерминирован (одинаковые контейнеры → одинаковый YAML), его можно диффать.
В логе/статусе движок пишет `дашборд настроен: N ссылок, страниц: M`; при ошибке
загрузки страницы добавляется предупреждение `страница ... не загружена`.

## 5. Проверка

На тестовом наборе (AdGuard, Uptime Kuma, Jellyfin, qBittorrent, Dashy):

```
Proxmox      https://192.168.1.240:8006/
Jellyfin     http://192.168.1.163:8096
qBittorrent  http://192.168.1.36:8090
AdGuard      http://192.168.1.108:3000
Dashy        http://192.168.1.35:4000
Uptime Kuma  http://192.168.1.94:3001
```

`curl http://192.168.1.35:4000/` → 200; в конфигах нет ни одного `localhost`.
Дополнительно: `curl http://<dashy-ip>:4000/conf2.yml` → 200, ссылки
`localhost:5001/compose/...` переписаны на `http://<dockge-ip>:5001/compose/...`.

## 6. Addon-приложения (Runtipi, Dockge)

В upstream это не обычные установщики: `ct/<app>.sh` — заглушка, а реальная установка
лежит в `tools/addon/<app>.sh` и выполняется **внутри** готового контейнера.
Движок определяет это так: нет `install/<app>-install.sh`, но есть addon-скрипт.

Путь установки:

1. создаётся базовый LXC из `ct/docker.sh` с именем **`<app>-addon`**
   и `features: nesting=1,keyctl=1`;
2. внутри через `pct exec` запускается addon (с ретраями скачивания, ответ `y` на вопрос);
3. проверяется порт (`runtipi:80`, `dockge:5001`) с повторами;
4. контейнер попадает в `containers.json`, ссылка — в дашборд.

Проверено на Dockge: CT 208 `dockge-addon`, `http://192.168.1.26:5001` (healthy),
ссылка добавлена в Dashy. Runtipi идёт тем же путём.

SMB Share — отдельный CT (Docker + Dockge + стек samba, см. `docs/smb-share.md`).
В дашборде у него две ссылки: страница стека в Dockge этого CT и
`smb://<ip>/smb_share`.

### 6.1. Готовые compose-шаблоны Dockge для conf2

Старый `start-samohosting` (install.samohosting.ru) клал в Dockge набор готовых
compose-файлов; теперь их создаёт движок в CT приложения `dockge`
(`DOCKGE_STACKS_DIR=/opt/stacks`, роль — `/opt/stacks/<name>/compose.yaml`):

| Стек | Ссылка в conf2 | Назначение |
|---|---|---|
| `dockur-windows` | `/compose/dockur-windows` | Windows в Docker (Dockur) |
| `webtop` | `/compose/webtop` | Linux-рабочий стол в браузере |
| `dockur-macos` | `/compose/dockur-macos` | macOS в Docker (Dockur) |
| `openproject` | `/compose/openproject` | OpenProject (kanban/gantt) |
| `emulatorjs` | `/compose/emulatorjs` | Эмулятор ретро-игр |
| `libreoffice` | `/compose/libreoffice` | LibreOffice в браузере |

Шаблоны перенесены из старого репозитория, в комментариях подставлен реальный IP
хоста (в `openproject` — `OPENPROJECT_HOST__NAME`). `ensure_dockge_stacks()`
создаёт/обновляет файлы при установке и повторном запуске, но **не запускает**
стеки: пользователь запускает нужный из Dockge. Ссылки `/compose/<stack>` в
`conf2.yml` переписываются на Dockge-CT.

## 6.2. VM-приложения (`qm`)

Каталог содержит 15 VM-приложений (`type: vm`). Движок запускает
`vm/<app>.sh` из Community Scripts в unattended-режиме (`VM_UNATTENDED=1`) и
передаёт `VM_VMID`, `VM_HOSTNAME`, `VM_CORES`, `VM_RAM`, `VM_DISK_SIZE`,
`VM_STORAGE`, `VM_ISO_STORAGE`, `VM_BRIDGE`, `VM_START=yes`; ресурсы берутся из
каталога (`catalog/build.py` парсит `CORE_COUNT`/`RAM_SIZE`/`DISK_SIZE`).
Особенности:

- VMID выдаётся из общего пула `.200–.250` с проверкой и `pct list`, и `qm list`;
- при выборе VM движок ставит приложения последовательно (VM-скрипты ставят
  пакеты на хост);
- `pimox-haos-vm` только для ARM64 — на amd64 помечается `unsupported`;
- `netbird-server` требует публичный домен `VM_NETBIRD_DOMAIN` (без него —
  понятная ошибка);
- для ISO-установщиков (`nextcloud-vm`, `owncloud-vm`, `truenas-vm`,
  `umbrel-os-vm`, `zimaos-vm`) создаётся и стартует VM, а в сообщении остаётся
  подсказка завершить установку в консоли Proxmox;
- IP гостя определяется через qemu-guest-agent, иначе по MAC из `ip neigh`.

Проверено на VM 900: `mikrotik-routeros` создал VM 208 (2 CPU / 512 MB / 8 GB,
`running`), повторный запуск вернул `skipped` без дубля.

## 7. Экран завершения

После установки (когда нет ошибок) wizard показывает:

```
Ваша домашняя лаборатория готова!
Ваш дашборд: http://<dashy-ip>:4000
Ваш Proxmox: https://<host-ip>:8006
Не поддержаны: dockge, runtipi
Итог: установлено N, уже было M, с ошибкой 0, не поддержано K
```

Ссылки приходят из `install-state.json` (`links.dashboard`, `links.proxmox`),
их формирует движок после настройки дашборда. Ссылка на дашборд выводится только
если Dashy входил в выбранный набор; при ручной установке без дашборда показывается
только Proxmox.
