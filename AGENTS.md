# AGENTS.md — samohosting-iso-v2

Контекст проекта, который нужно учитывать без напоминаний.

Сервер: `pve-samohosting`, Proxmox VE 9.2.20 (Debian 13), x86_64, 16 потоков, 93 GB RAM.
Работа идёт под **root**; деструктивные операции на хосте (`pct/qm destroy`, диски, `/etc/pve`,
сеть) — только после явного подтверждения. Временные файлы — в `/tmp/opencode`.
Лабораторная VM проекта — VMID 900 (`pve-samohosting`), 16 GB RAM, 12 vCPU, снапшот `golden`.

Источники истины:
`PROJECT_DESCRIPTION.md` (требования, v1.1 draft), `docs/architecture.md` (декомпозиция, на русском),
`docs/automated-vm-install.md` (автоустановка PVE в VM на S0/S1, скрипты `devlab/`),
`docs/dev-loop.md` (быстрый цикл разработки без пересборки ISO: base/reset/push),
`docs/catalog-upstream.md` (что даёт Community Scripts: скрипты, теги, метаданные сайта),
`docs/catalog.md` (реализация каталога S2: build.py, маппинг, пресеты, снапшот),
`docs/wizard.md` (вход в wizard, проверка сети, структура меню),
`docs/network-requirements.md` + `docs/upstream-hosts.txt` (внешние ресурсы установки),
`docs/proxy.md` (прокси: SOCKS5/HTTP, применение к apt и контейнерам),
`docs/layout.md` (карта: что лежит в репозитории, что — в установленной системе),
`docs/testing.md` (что и как тестируем: L0–L4, автотест UI, матрица установок),
`docs/dashboard.md` (Dashy: порядок установки, конфиг из GitHub, подстановка IP),
`docs/smb-share.md` (общая папка /mnt/smb_share, стек Samba в Dockge, торренты),
`docs/uptime-kuma.md` (автосоздание админа и мониторов установленных сервисов),
`docs/credentials.md` (пароли приложений: автосоздание, файл, ссылка в nextExplorer),
`docs/remove-samohosting.md` (команда remove-samohosting: что удаляется/сохраняется),
`docs/performance.md` (параллельная установка; APT-кэшер убран — хост не модифицируем).

## Что это за проект

**Proxmox Selfhosting Edition ISO v2** — загрузочный USB-образ, который превращает голую x86-64
машину в готовый домашний сервер за один заход: unattended-установка Proxmox VE, каталог
Community Helper Scripts, рекомендованный пресет, проверка ресурсов, автоматический деплой LXC/VM
и преднастроенный дашборд (Homepage, альтернатива Homarr).

- Каноническое имя/каталог: `Proxmox_samohosting_edition_iso_v2`, версия проекта 2.0.
- Не связан с Proxmox Server Solutions GmbH; upstream не форкаем и не зеркалируем — потребляем
  `community-scripts/ProxmoxVE`, пиним ревизию.
- Definition of done: холодная загрузка → рабочий дашборд ≤ 45 минут, ноль команд в терминале.
- Не в scope: кластеризация/HA/Ceph, k8s, fleet management, удалённый доступ (только документация),
  произвольное железо и 32-bit.

## Инварианты архитектуры (нарушать нельзя)

1. **Хост меняет только `engine`.** Wizard, CLI и build не вызывают `pct`/`qm`/`pvesh` напрямую.
2. **`planner` не знает про Proxmox** — вход `facts.json` + `catalog.json`, чистые функции.
3. **Fit-gate пересчитывается внутри `engine` непосредственно перед созданием**, UI-вердикту не доверяем.
4. **`catalog` и `planner` — чистые функции**; сеть/диск/CLI только в адаптерах (`sync`, `pve`, `upstream`).
5. Никаких модулей-помоек (`utils`, `common`, `models`, `helpers`). Дробим по границе отказа.
6. Снапшот каталога генерируется на сборке — руками не правится. Апп, которого нет в маппинге,
   попадает в «Other», а не исчезает.
7. Деплой идемпотентен и журналируется (`/var/lib/samohosting_installer/journal.jsonl` + state), повторный запуск
   чинит, а не дублирует.

## Блоки (docs/architecture.md, ~15 штук)

`contracts` (JSON Schema + `pins.lock`) · `platform/pve` (capability matrix, эталонный answer) ·
`catalog` (discover→normalize→enrich→group→validate) · `planner` (resolve/fit/ipam/order) ·
`render` (services.yaml, summary, credentials) · `host` (facts, netprobe) · `pve` (обёртки CLI) ·
`upstream` (runner, capability probe) · `health` · `store` (state/journal/lock) · `engine` ·
`wizard` (FastAPI + Jinja2/HTMX + TUI) · `cli` (`selfhost status|repair|update|catalog|destroy`) ·
`build` (fetch/answer/payload/remaster/sign/repro) · `devlab` (base/cold, slirp/tap, assert).

## Ключевая логика, которую легко сделать неправильно

- **Fit-вердикты**: RAM usable = total − 1.5 GB резерв гипервизора − ZFS ARC; `tight` >80%,
  блок >100%. Диск: `tight` >85% свободного пула. CPU: `tight` >1× потоков, блок >2×.
  Приложение, которому не хватает ресурсов само по себе, — `does not fit` независимо от суммы.
  Никогда не «уменьшаем» приложение молча и не прячем `tight` за дефолтом.
- **Community Scripts core**: версия `community-scripts/core` закреплена в
  `build.toml → [catalog].core_ref` и передаётся как `COMMUNITY_SCRIPTS_CORE_URL`
  (подстановка — `devlab/wizard_dist.py`, `dist/install-engine.py`). Движок создаёт
  `/usr/local/community-scripts/diagnostics` (`DIAGNOSTICS=no`) и кладёт в `PATH` заглушку
  `whiptail`, чтобы helper-скрипты не вставали на интерактивных whiptail-окнах.
- **IPAM**: IP-адрес контейнера выдаёт DHCP-сервер сети в момент создания CT, после
  чего движок фиксирует именно этот адрес статикой: передаёт upstream-хелперам
  `var_net=dhcp` (без `var_gateway`/`var_ns`), читает фактические IPv4/prefix/шлюз из CT
  (`ip -4 -o addr show eth0`, `ip -4 route show default`), пишет `/etc/network/interfaces`,
  меняет `pct set -net0 ip=<ip>/<prefix>,gw=<gw>`, гасит DHCP-клиент и применяет адрес на
  живом CT (`assign_static_ip`/`finalize_ct_ip`). Итог пишется в `logs/network.log`
  (`dhcp: <ip> → static`) и `containers.json`; ссылки/пароли/health-проверки стабильны
  после перезагрузки (проверено без DHCP-сервера). Если DHCP не выдал адрес — CT удаляется,
  установка падает с понятной ошибкой; если статику применить не удалось — CT возвращается
  на DHCP с предупреждением в сообщении. Статических пулов `.200–.250`, ping/ARP-проверок
  и файлов `ip.base`/`ip.pool` нет. Host-скрипт CIFS-монта всё равно определяет текущий IP
  Samba-CT по CTID. Для защиты от повторной выдачи адреса роутером после истечения аренды
  рекомендуются DHCP-резервации по MAC CT.
  Хост при автоустановке получает адрес по DHCP (`network.mode = "dhcp"`), IP/MAC в ISO не вшиваются;
  лабораторный MAC VM живёт только в `devlab/config.sh`, IP ищется `devlab/find-lab-ip.py`.
- **Порядок**: волны из `after`/`requires`, параллелизм по умолчанию 2. Дашборд создаётся первым,
  рендерится последним; упавшие сервисы идут в группу «Needs attention».
- **Health**: `ok` / `degraded` / `failed`; контейнер запустился, но сервис не отвечает — `degraded`.
- **Сборка**: `build.sh` из `build.toml` + `pins.lock` даёт байт-идентичный ISO; всё скачанное
  проверяется по sha256, релиз подписывается GPG.
- **Offline**: снапшот каталога встроен всегда; `offline_bundle = true` добавляет скрипты и шаблоны
  (+1.5–3 GB). Футер всегда показывает коммит каталога и возраст снапшота.
- **ONLYOFFICE + nextExplorer**: `onlyoffice` входит в фирменный пресет (CT, порт 8083).
  После установки движок читает JWT-секрет из `/etc/onlyoffice/documentserver/local.json`,
  прописывает в `/etc/nextExplorer/.env` `PUBLIC_URL=http://<ip>:3000` и `ONLYOFFICE_*`
  (`LANG=ru`, `FORCE_SAVE=true`), перезапускает сервис только при изменении файла.
  URL/JWT-секрет, инструкция отключения интеграции и блок «Рекомендуемые IP-адреса и порты»
  (сервис — IP:порт, в самом начале файла после заголовка) выводятся в
  `/mnt/credentials/credentials.txt`; в TUI после успешной
  установки у приложений показывается IP:порт, а финальная подсказка ведёт в раздел
  «Пароли, IP-адреса и порты» на дашборде. Сетевые/TLS-сбои установки CT (`curl` 35/28/56,
  DNS GitHub, обрывы) движок повторяет до 4 раз с очисткой и пересозданием CT.
- **Репозитории после установки**: firstboot-хук отключает `pve-enterprise` и `ceph`
  (без подписки отдают 401 и ломают apt) и включает `pve-no-subscription`.
  `apt-get update` обязан работать сразу после установки; подписка — ручное включение.
- **Консоль после установки**: при первой установке `selfhost-wizard-tui` занимает tty1
  (curses, русский интерфейс, шрифт `CyrSlav-Terminus32x16` с fallback), но НЕ включён в
  автозагрузку; после перезагрузки на tty1 штатный PVE login. Повторный запуск —
  `start-samohosting`; на обычном PVE ставится `start-install.sh`
  (bootstrap с GitHub). Аварийный вход — `Ctrl+Alt+F2`..`F6` и SSH. Веб-заглушки на `:8000` нет.
- **Доставка wizard/движка/каталога**: `build.toml [wizard]` задаёт `tui_url`, `engine_url`,
  `catalog_url` (`[catalog].presets_url` — пресеты). Хук вшивает fallback-копии и пишет URL-ы
  в `/etc/samohosting_installer/*.url`; `run-wizard.sh` и TUI обновляют файлы с GitHub при
  старте (с проверкой синтаксиса/JSON и fallback при недоступности). Публикация без
  пересборки ISO — `devlab/build-dist.sh` → `dist/` → GitHub; смена
  источника — правка `build.toml` + пересборка ISO. В dist движок должен быть уже с
  подставленным `@KUMA_MONITORS_JS@` (это делает `devlab/wizard_dist.py`).
- **Экран выбора диска в ISO**: `devlab/build-iso.sh` кладёт отрендеренный
  `devlab/firstboot/disk-picker.sh` (с подставленным `@RECOMMENDED_DISK_GB@` из
  `devlab/wizard_dist.py`) как `/selfhost-disk-picker.sh` и патчит `/init` в
  `/boot/initrd.img` (`devlab/patch-initrd.py`) — обёртка вместо `proxmox-fetch-answer.real`
  показывает предупреждение/выбор диска на tty1, ждёт Enter на «Продолжить» (без таймаута),
  затем подставляет `disk-list = ["<диск>"]`. Если выбранный диск меньше порога
  рекомендуемого набора (сумма `resources.disk_gb` фирменного пресета + 32 GB запаса PVE,
  сейчас 114 GB), показывается красное предупреждение «Важно! выбранный диск менее размера
  достаточного для рекомендуемого набора! Будет доступна только ручная установка выбранных
  приложений». При смене версии PVE ISO проверить anchor в `/init` (сборка упадёт, если
  не найден). Автотест обёртки — `python3 devlab/disk-picker-test.py`.
- **Гейт малого диска в TUI**: если системный диск меньше того же порога, автозапуск
  фирменного пресета не взводится, пункт 1 помечается `[недоступно: мал диск]`, экран
  явно пишет «Автоустановка набора недоступна из-за размера диска… Установите приложения
  вручную в пункте 2»; ручной выбор в пункте 2 остаётся доступен. Порог считается в
  `recommended_disk_required_gb` (`wizard-tui.py`, `AUTO_DISK_RESERVE_GB = 32`) и
  `wizard_dist.recommended_disk_required_gb`; тест — `python3 devlab/disk-limit-test.py`.

## Порядок работы

Вертикальные срезы S0→S5 (devlab → answer+firstboot → catalog на снапшоте → planner+engine на одном
приложении → дашборд/пресет → repair и инъекция отказов). До S1 UI не пишем, до S3 каталог может
быть захардкоженным JSON.

Стиль: Python 3.12, `ruff`, `shellcheck`, `yamllint`; документы и комментарии — по-русски, если
рядом уже русский текст. Тесты: contract-тесты адаптера на фикстурах, снапшоты нормализации,
табличные тесты fit-математики, QEMU E2E (OVMF, DHCP и static), failure injection.
