# Автоматическая установка PVE в виртуальную машину (S0/S1)

Рабочий документ devlab. Отвечает на вопрос: «как мы собираем установочный ISO и как
убеждаемся, что автоустановка реально прошла». Отсылаться сюда можно из задач, коммитов
и обсуждений; всё, что здесь описано, воспроизводится командами из `devlab/`.

Статус: S0 (VM и консоль) + S1 (answer-файл, firstboot-хук, ассерты).
Не входит: каталог, planner, wizard, дашборд — это S2–S4.

---

## 1. Что именно автоматизируется

Два разных действия, которые легко перепутать:

| Шаг | Что берём | Что доказываем |
|---|---|---|
| **S0 — база** | официальный `proxmox-ve_9.2-1.iso` | VM вообще стартует с ISO, установщик доходит до конца, хост грузится |
| **S1 — наш ISO** | официальный ISO + `answer.toml` + firstboot-хук через `proxmox-auto-install-assistant` | установка идёт без единого нажатия и заканчивается нашим кодом первого запуска |

`devlab/run.sh` делает сразу S1 на чистой VM. Стоковый ISO отдельно гонять не нужно —
он всё равно скачивается и проверяется как вход S1.

Важно: сторонние «one-click» образы не используются. Всё собирается из официального ISO
с нашим answer-файлом, поэтому мы контролируем каждое поле установки.

## 2. Поток

```
build.toml ──render-answer.py──► answer.toml ──validate-answer──► ok
                                                   │
proxmox-ve_9.2-1.iso (sha256) ──prepare-iso──► selfhost-v2-dev.iso (+ answer + hook)
                                                   │
                                          qm create/start (OVMF, virtio-scsi)
                                                   │
                                     автоустановка, reboot-mode = power-off
                                                   │
                                     qm set --boot order=scsi0; qm start
                                                   │
                            firstboot hook: маркер + отчёт + консольный wizard
                                                   │
                                   assert.sh ──► evidence.json + скриншот
```

## 3. Файлы и роли

| Файл | Роль |
|---|---|
| `build.toml` | единственный файл, который правит мейнтейнер: FQDN, доступ, ФС, сеть, MAC |
| `devlab/config.sh` | параметры этой VM: VMID, RAM/CPU/диск, сторадж, бридж, имена ISO |
| `devlab/render-answer.py` | `build.toml` → `answer.toml`; подставляет root-пароль (в лаборатории фиксированный, `generate` — для релиза) и SSH-ключи |
| `devlab/firstboot/install-firstboot.sh` | payload первого запуска: маркер, отчёт, заглушка setup-сервиса |
| `devlab/preflight.sh` | проверки площадки, ничего не меняет |
| `devlab/fetch-iso.sh` | скачивание официального ISO + sha256 |
| `devlab/build-iso.sh` | ключи → answer → validate → prepare-iso → inspect-iso |
| `devlab/create-vm.sh` | `qm create` + `qm start` |
| `devlab/run.sh` | оркестратор: preflight → build → install → boot → assert |
| `devlab/assert.sh` | проверки по SSH и HTTP, пишет `devlab/out/evidence.json` |
| `devlab/screenshot.sh` | снимок экрана VM через QEMU monitor (без остановки VM) |
| `devlab/destroy.sh` | удалить VM (`--all` — ещё и собранный ISO) |

Выходные артефакты — `devlab/out/`: `answer.toml`, `evidence.json`, `checks.tsv`, скриншоты.

## 4. Как запускать

```bash
cd /opt/samohosting-iso-v2

bash devlab/preflight.sh          # только проверки
bash devlab/build-iso.sh          # только собрать ISO
bash devlab/run.sh                # чистый прогон (VMID должен быть свободен)
bash devlab/run.sh --force        # снести предыдущую VM и прогнать заново
bash devlab/destroy.sh            # убрать VM после разбора
```

Один прогон: сборка ISO 1–3 мин (xorriso перепаковывает ~1.7 GB), установка 2–5 мин,
проверки — до 5 мин ожидания SSH.

## 5. Что происходит по шагам

### 5.1 preflight

Проверяет: root, `/dev/kvm`, nested virtualization, наличие `qm`/`pvesm`/ассистента/xorriso/ssh,
свободное место на `local` (ISO) и `local-lvm` (диск VM), что VMID свободен, что выбранный
IP не отвечает, а MAC не занят другой VM на этом хосте (ARP-записи после удаления VM висят
STALE и конфликтом не считаются). Любой FAIL — выход с кодом 1 до всех изменений.

### 5.2 ISO

Скачивается `https://enterprise.proxmox.com/iso/proxmox-ve_9.2-1.iso`, sha256 сверяется
с опубликованным значением (`4e88fe41…6c`). Файл кладётся в `/var/lib/vz/template/iso/`
и переиспользуется, пока хеш совпадает.

### 5.3 answer.toml

Генерируется из `build.toml`, вручную не правится. Ключевые решения:

- `reboot-mode = "power-off"` — после установки VM выключается, а не перезагружается.
  Это принципиально: ISO остаётся подключённым, и при обычном reboot установщик
  запустился бы снова по кругу. Мы сами меняем boot order и стартуем диск.
- `root-password = "samohosting"` — фиксированный пароль из `build.toml`, вшивается в ISO.
  Осознанное упрощение лаборатории: пересборка не меняет доступ. ISO с фиксированным
  паролем считается чувствительным артефактом; для релиза в `build.toml` ставится `generate`
  (однократная генерация в `devlab/out/root-password`, 0600).
- `network.source = "from-dhcp"` (`[network].mode = "dhcp"`) — адрес, шлюз и DNS
  установленная Proxmox VE получает по DHCP от роутера, как при обычной автоустановке;
  IP и MAC хоста в ISO/answer не вшиваются. Для лаборатории MAC виртуальной VM всё равно
  фиксируется в `devlab/config.sh` (это не попадает в ISO) — по нему `devlab/find-lab-ip.py`
  находит выданный DHCP-адрес в ARP-таблице моста. Режим `static` в `render-answer.py`
  остаётся поддержанным (`cidr`, `gateway`, `dns`, `mac` + `filter.ID_NET_NAME_MAC`).
- `disk-setup.filesystem = "ext4"`, выбор диска:
  - при `[storage].disk = "auto"` в answer пишутся маркер `# selfhost-disk-auto` и
    `filter.DEVNAME = "/dev/[nsv]*"`; перед установкой обёртка (см. 5.4.1) заменяет это
    на `disk-list = ["<выбранный>"]`. Приоритет по умолчанию (первый выбранный в списке):
    SATA SSD (`sd*`, `rotational=0`) → NVMe → SATA HDD → virtio; USB/removable исключаются;
  - при явном `disk = "sda"`/`"nvme0n1"` пишется `disk-list = ["sda"]` (ровно один диск,
    для `ext4`/`xfs` больше одного нельзя). Выбор диска не показывается, но экран
    предупреждения с кнопкой «Продолжить» показывается всегда.
  `disk-list` и `filter` вместе запрещены. ZFS отложен: внутри VM он медленный и добавляет
  переменных.
- `[first-boot] source = "from-iso"`, `ordering = "fully-up"` — хук запускается, когда
  `qm`/`pct`/`pvesh` уже доступны.

`validate-answer` вызывается на каждом билде. Дрейф схемы ломает сборку, а не установку.

### 5.3.1 Пин `community-scripts/core`

Скрипты `community-scripts/ProxmoxVE` подключают общее ядро из отдельного репозитория
`community-scripts/core`; раньше оно тянулось с плавающего `main` и ломало автоустановку
при изменениях upstream. Теперь:

- коммит ядра закреплён в `build.toml → [catalog].core_ref`;
- `devlab/wizard_dist.py` подставляет его в URL `COMMUNITY_SCRIPTS_CORE_URL`
  (`https://raw.githubusercontent.com/community-scripts/core/<commit>`) и в движок,
  и в `dist/install-engine.py`;
- движок передаёт `COMMUNITY_SCRIPTS_CORE_URL` всем helper-процессам и перед запуском
  создаёт `/usr/local/community-scripts/diagnostics` с `DIAGNOSTICS=no` — иначе свежий
  core спрашивает в whiptail про отправку диагностики;
- в начало `PATH` helper-процессов кладётся заглушка `whiptail`
  (`/opt/samohosting_installer/bin/whiptail`): `msgbox`/предупреждения о свободном месте
  закрываются автоматически, вопрос о диагностике получает «нет». Без неё unattended-режим
  core всё равно мог показать модальное окно и зависнуть.

### 5.4 prepare-iso

```bash
# хук рендерится render-hook.py: URL-ы из build.toml, TUI, движок,
# пресеты и снапшот каталога вшиваются в него как fallback
proxmox-auto-install-assistant prepare-iso proxmox-ve_9.2-1.iso \
  --fetch-from iso --answer-file devlab/out/answer.toml \
  --on-first-boot devlab/out/install-firstboot.sh \
  --output /var/lib/vz/template/iso/selfhost-v2-dev.iso
```

В ISO появляется пункт «Automated Installation», который выбирается сам через 10 секунд.
`inspect-iso` после сборки показывает, что answer и хук действительно внутри.

### 5.4.1 Экран подтверждения и выбора диска

Штатного pre-install хука у Proxmox auto-installer нет, поэтому `devlab/build-iso.sh`
после `prepare-iso` дорабатывает загрузочный образ:

- `devlab/firstboot/disk-picker.sh` кладётся в корень ISO как `/selfhost-disk-picker.sh`;
- `devlab/patch-initrd.py` патчит `/init` в `/boot/initrd.img`: до `switch_root` в overlay
  установщика кладётся обёртка вместо `/usr/bin/proxmox-fetch-answer` (оригинал
  сохраняется как `proxmox-fetch-answer.real`);
- затем `xorriso` заменяет `/boot/initrd.img` и добавляет скрипт в готовый ISO.

При запуске автоустановки обёртка (вывод на `/dev/tty1`, stdout остаётся answer-файлом):

0. проверяет IPv4 после `dhclient` из `unconfigured.sh`:
   - если адрес получен — на экране диска показывается `Сеть (DHCP): <ip>`;
   - если IPv4 нет (`0.0.0.0`/только loopback/169.254) — установка останавливается
     на этом же этапе с предупреждением «сеть по DHCP не получена», просьбой проверить
     кабель/роутер/DHCP и перезагрузить ПК (чтобы не получить хост с `0.0.0.0`);
1. показывает сообщение «Уважаемый пользователь, сейчас будет произведена установка
   Proxmox Samohosting Edition v2… ВАЖНО! будет полностью стерт диск …»;
2. если дисков несколько (режим `disk = "auto"`), показывает список с размером, типом
   и моделью; стрелки — выбор, Enter — зафиксировать выбор и перейти к «Продолжить»;
   для одного диска и при явном `disk-list` список не показывается;
   если выбранный диск меньше порога рекомендуемого набора (сумма `resources.disk_gb`
   его приложений + 32 GB запаса PVE; при сборке подставляется в `disk-picker.sh`
   как `@RECOMMENDED_DISK_GB@`, сейчас 114 GB), на экране красным показывается
   «Важно! выбранный диск менее размера достаточного для рекомендуемого набора!
   Будет доступна только ручная установка выбранных приложений»;
3. ждёт нажатия Enter на кнопке «Продолжить» — таймаута нет, без подтверждения установка
   не начинается;
4. показывает финальное окно-уведомление: «Сейчас будет произведена первая часть установки
   ОС, затем ПК будет выключен. После выключения ПК: удалите установочную флешку;
   включите ПК для продолжения установки. Подсказка: если после включения —
   не происходит продолжение установки, проверьте в настройках BIOS, что
   загрузка выбрана с диска, который Вы выбрали на предыдущем экране» и кнопку
   `[ Понял, начинаем установку! ]`, ждёт Enter;
5. только затем отдаёт изменённый answer автоустановщику.

Патч привязан к `/init` из PVE 9.2-1 (sha256 закреплён в `devlab/fetch-iso.sh`);
при обновлении версии ISO `patch-initrd.py` должен найти ожидаемый фрагмент `/init`
и упадёт на сборке, если он изменился.

### 5.5 VM

`qm create` с параметрами: OVMF (`pre-enrolled-keys=0`), virtio-scsi-single, 40 GB на
`local-lvm`, 120 GB (для полного E2E с 9 приложениями; для минимальной установки
достаточно 40 GB), 16 GB RAM (нижний порог тренировки), 12 ядер, `--cpu host`, фиксированный MAC
лабораторной VM (только для devlab, в ISO не входит), последовательная консоль и QEMU agent.
Загрузка — `order=ide2`.

Про ядра: на время установки 4 и 12 ядер дают одинаковые 127 с (dpkg распаковывает пакеты
почти линейно и упирается в диск), но 12 vCPU оставлены как запас для S3+, где параллельно
живут контейнеры и вложенные VM. Это scheduling hint, а не жёсткое резервирование.

### 5.6 Установка и переключение на диск

`run.sh` ждёт перехода VM в `stopped` (до 20 минут). Если установщик упал, он остаётся
на экране ошибки, VM продолжает работать — прогон завершается FAIL с подсказкой и снимком.
После `power-off`: `qm set --boot order=scsi0`, `qm start`.

### 5.7 firstboot-хук

Скрипт запускается один раз пакетом `proxmox-first-boot`:

1. **чинит apt-репозитории**: отключает `pve-enterprise` и `ceph` (без подписки они
   отдают 401 и ломают `apt-get update`) и добавляет `pve-no-subscription`.
   Решение осознанное: продукт ставится домашним пользователям без подписки;
   у кого подписка есть — включает enterprise обратно вручную;
2. пишет `/root/selfhost-firstboot.done` (маркер) и `/root/selfhost-firstboot.report`
   (FQDN, ядро, `pveversion`, диски, ФС, стораджи, список apt-репозиториев);
3. **настраивает кириллицу на консоли**: шрифт `CyrSlav-Terminus32x16` (fallback на
   `CyrSlav-Terminus16`, `8x16`), `CODESET="CyrSlav"`, `FONTFACE="Terminus"`, затем
   `setupcon`; путь к шрифту пишется в `/etc/samohosting_installer/console-font`.
   Без этого русский TUI выглядит пустыми прямоугольниками (стандартный `Lat15` без кириллицы);
4. раскладывает **fallback-копии** TUI, движка, снапшота каталога и пресетов и сохраняет
   URL-ы обновления в `/etc/samohosting_installer/{tui,engine,catalog}.url`
   (плюс `presets.url`, `ip.base`, `domain`);
5. **запускает (не включает в автозагрузку)** `selfhost-wizard-tui.service` на tty1
   (веб-заглушки нет); юнит лежит в `/etc/systemd/system`, но symlink в
   `multi-user.target.wants` не создаётся. После перезагрузки wizard сам не стартует,
   на tty1 возвращается штатный PVE-login; запустить снова — `start-samohosting`
    из PVE shell. `ExecStart` —
   `/opt/samohosting_installer/run-wizard.sh`: перед запуском TUI он пытается обновить
   `wizard-tui.py`, `install.py` и `catalog.json` по URL из `/etc/samohosting_installer/*.url`,
   проверяет Python-синтаксис и JSON, а при недоступности источника оставляет встроенные
   файлы. Журнал обновлений — `/var/log/samohosting_installer-update.log`;
6. **занимает консоль tty1 на первый запуск**: `getty@tty1.service` остаётся enabled,
   но из-за `Conflicts=getty@tty1.service` останавливается на время работы wizard;
   `selfhost-wizard-tui.service` показывает полноэкранный TUI на `/dev/tty1`.
   После перезагрузки (сервис не в автозагрузке) снова появляется стандартный PVE login;
7. всё логирует в `/var/log/selfhost-firstboot.log`.

Ограничения ассистента: файл ≤ 1 MiB, обязателен shebang, доступны только интерпретаторы,
которые есть в свежеустановленной системе. Поэтому хук генерирует файлы сам, а не тащит их с собой.
Сейчас рендер хука — около 408 КБ (TUI, движок, снапшот каталога и пресеты помещаются с запасом).

### 5.7.1 Доставка wizard, движка и каталога с GitHub

Код wizard и движок не «прибиты» к ISO: образ содержит только launcher и fallback-копии,
а актуальные файлы забираются с GitHub по URL из `build.toml`:

```toml
[catalog]
presets_url = "https://raw.githubusercontent.com/<org>/<repo>/<branch-or-sha>/presets.toml"

[wizard]
tui_url     = "https://raw.githubusercontent.com/<org>/<repo>/<branch-or-sha>/wizard-tui.py"
engine_url  = "https://raw.githubusercontent.com/<org>/<repo>/<branch-or-sha>/install-engine.py"
catalog_url = "https://raw.githubusercontent.com/<org>/<repo>/<branch-or-sha>/catalog.json"
```

- В `raw`-URL можно указать ветку (`main`) или пин-коммит (`<sha>`) — от этого
  зависит, обновляется ли установка сама или требует пересборки ISO.
- **Обновление без пересборки ISO**: правим файлы в репозитории GitHub → при следующем
  запуске `selfhost-wizard-tui.service` (перезагрузка/рестарт) launcher обновит TUI,
  движок и каталог; перед стартом установки TUI дополнительно обновляет движок из
  `engine.url` в отдельном процессе (с проверкой синтаксиса; при сбое остаётся текущий
  файл), не блокируя экран прогресса.
- **Миграция на другой репозиторий/URL**: меняем URL в `build.toml` и пересобираем ISO.
  В ISO попадают новые значения, хук записывает их в `/etc/samohosting_installer/*.url`
  (уже существующие локальные `.url` сохраняются — их можно поправить руками или удалить).
- **Публикация файлов**: `bash devlab/build-dist.sh` собирает `dist/`
  (`wizard-tui.py`, `install-engine.py`, `catalog.json`, `presets.toml`,
  `run-wizard.sh`, `start-samohosting.sh`). Движок в dist уже отрендерен (подставлен JS
  мониторов Uptime Kuma). Каталог `dist/` коммитится в ветку GitHub.
- **Офлайн/недоступный GitHub**: launcher качает три файла параллельно, делает до двух попыток с короткими таймаутами
  (`--connect-timeout 3 --max-time 8`), затем TUI стартует на встроенных копиях.
  `catalog.json` и пресеты также лежат в хуке; установка не зависит от сети для старта UI.
- **Локальная проверка URL**: журнал `/var/log/samohosting_installer-update.log` показывает
  `updated ... from ...` или `update failed: ...`; проверка выполняется заменой URL на
  тестовый HTTP-сервер (см. `docs/testing.md`).

Консоль: при первой установке `selfhost-wizard-tui.service` занимает `/dev/tty1`
(`Conflicts=getty@tty1.service`) и показывает wizard; в автозагрузку сервис не включён.
После перезагрузки на tty1 — штатный PVE-login. Повторный запуск wizard из PVE shell:

```bash
start-samohosting
```

Удалить Wizard и служебные файлы установщика с хоста (контейнеры, VM и сервисы
остаются; восстанавливаются исходные apt-источники и настройки консоли):

```bash
remove-samohosting --dry-run   # посмотреть план
remove-samohosting --yes       # удалить; команда удаляет и саму себя
```

Подробно, что удаляется и что сохраняется, — в `docs/remove-samohosting.md`.

На хосте PVE, установленном из обычного ISO Proxmox (без нашего ISO), wizard можно
поставить и запустить bootstrap-скриптом:

```bash
curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash
```

Скрипт скачивает `wizard-tui.py`, `install.py`, `run-wizard.sh`, каталог/пресеты
из GitHub `dist/`, создаёт `/etc/samohosting_installer/*.url`, юнит и команды
`start-samohosting` / `remove-samohosting`; сервис не включается в автозагрузку и не
запускается автоматически. На обычном PVE `remove-samohosting` удаляет только файлы
Wizard и не меняет apt-источники или шрифт консоли.
Команда `start-samohosting` в интерактивном терминале (SSH / Web GUI Shell) запускает TUI
прямо в этом терминале (а если установка уже идёт — сразу открывает экран прогресса);
без tty (из скриптов) — через сервис на tty1. Аварийный вход: `Ctrl+Alt+F2`…`F6`
и SSH.

### 5.8 Ассерты

`assert.sh` ищет VM в сети по MAC (ARP-скан через `devlab/find-lab-ip.py`), затем ждёт SSH
(не дольше 5 минут) и сверяет `hostname -f` с ожидаемым FQDN — чтобы не принять за нашу VM
чужой хост. Найденный DHCP-адрес кэшируется в `devlab/out/lab-ip`; `reset.sh`, `push.sh`
и `ui-test.sh` используют его, а при смене адреса находят заново. Отдельно ждёт firstboot-хук
(маркер, до 3 минут): `fully-up` наступает **позже** SSH, и без этого
ожидания проверки гоняются раньше, чем сервис успел стартовать. Затем проверки:

| Проверка | Критерий |
|---|---|
| `ssh` | вход по ключу `devlab/keys/devlab_ed25519` |
| `fqdn` | совпадает с `build.toml` |
| `pve_version` | `pve-manager/9.2…` |
| `firstboot_marker` | `/root/selfhost-firstboot.done` существует и непуст |
| `firstboot_report` | отчёт хука записан |
| `wizard_tui` | `selfhost-wizard-tui.service` активен (консоль занята wizard) |
| `getty_tty1` | `getty@tty1.service` enabled, но не active (tty1 занят wizard); после reboot — PVE-login |
| `pve_storage` | `local-lvm` в статусе `active` |
| `root_fs` | `df /` отвечает |
| `boot_order` | `boot: order=scsi0` (а не ISO) |
| `vm_mac` | MAC в конфиге VM совпадает с лабораторным MAC из `devlab/config.sh` |

Результат — `devlab/out/evidence.json`: время, VMID, IP, FQDN, список проверок, путь
к скриншоту. Скриншоты: `install-progress` (середина установки), `after-boot` (консоль
установленной системы), при провале — `install-failed`. Снимаются через QMP-сокет
`/var/run/qemu-server/<vmid>.qmp` командой `screendump`; VM при этом продолжает работать.

## 6. Ручная проверка

```bash
qm terminal 900                     # консоль VM (Ctrl+O)
qm config 900                       # диск, сеть, boot order
ssh -i devlab/keys/devlab_ed25519 root@"$(cat devlab/out/lab-ip)"
  cat /root/selfhost-firstboot.report
  systemctl status selfhost-wizard-tui
```

Скриншот без SSH: `bash devlab/screenshot.sh manual` → PNG в `devlab/out/`.

## 7. Почему bash, а не «нормальный язык»

Граница проходит по типу работы, а не по вкусу:

| Слой | Язык | Почему |
|---|---|---|
| Сборка ISO, `qm`, проверки площадки, ассерты | bash | это последовательность вызовов CLI; `qm`/`pvesm`/`ssh` — уже shell-инструменты |
| answer-файл, каталог, planner, fit-математика, движок, wizard | Python | TOML/JSON, схемы, HTTP, тесты; на bash это превращается в quoting-ад ради quoting-ада |

Правило: bash-скрипт — до ~200–300 строк и без структур данных; как только нужен разбор
JSON, словари или сервер — Python. `render-answer.py` — первый кусок будущего блока
`build/answer`; `devlab/*.sh` — обвязка площадки, которая позже станет `devlab/` из
`docs/architecture.md`.

## 8. Типичные отказы

| Симптом | Причина | Что смотреть |
|---|---|---|
| VM долго `running`, потом таймаут | установщик показал ошибку и ждёт | скриншот `install-failed`, `qm terminal 900` |
| `reboot-mode` не сработал, VM перезагрузилась в установщик | в answer нет `power-off` | `inspect-iso`, `devlab/out/answer.toml` |
| SSH не поднимается | DHCP не выдал адрес, VM не в сети, MAC не совпал с лабораторным | `qm terminal`, `ip a` в консоли, `python3 devlab/find-lab-ip.py --mac "$LAB_MAC" --bridge vmbr0` |
| «отвечает чужой хост» | старый адрес из кэша занят другим устройством | удалить `devlab/out/lab-ip`, перезапустить `find-lab-ip.py` |
| маркера firstboot нет | хук не включён/не выполнился | `journalctl -u proxmox-first-boot`, `/var/log/selfhost-firstboot.log` |

| `prepare-iso` падает на validate | разошлась схема answer | вывод `validate-answer`, версия ассистента |

## 9. Результаты контрольного прогона

Прогон 2026-12-13 на `pve-samohosting` (Ryzen 7 8745H, 16 потоков, 93 GB RAM), VMID 900:

| Параметр | Значение |
|---|---|
| Установка | **127 с** до `power-off`; на 4 и на 12 ядрах одинаково — узкое место не CPU, а распаковка пакетов и диск |
| Система | Proxmox VE 9.2.2, ядро 7.0.2-6-pve, 16 GB RAM, 12 vCPU |
| Проверки | 13/13 `ok`, `evidence.json` → `"passed": true` (включая `wizard_tui` и `getty_tty1`) |
| Диск VM | 40 GB: root 18 GB (13 GB свободно), `local-lvm` ~18 GB |
| Артефакты | `install-progress-*.png`, `after-boot-*.png`, `evidence.json`, `checks.tsv` |

Что видно на скриншотах: середина установки (88–90%, `configuring proxmox-first-boot:amd64` —
хук действительно внутри ISO) и консоль после загрузки: на tty1 сразу наш wizard
(русские подписи, шрифт `CyrSlav-Terminus`), без PVE welcome и login.

Что поймали на первом прогоне (уже исправлено):

1. **Гонка `fully-up` против SSH.** Ассерт успевал проверить маркер раньше, чем
   firstboot-хук выполнялся. Теперь `assert.sh` отдельно ждёт маркер и HTTP 200.
2. **Формат `qm config`.** `boot:` приходит как `order=scsi0`, а MAC — как `virtio=<mac>`,
   а не `macaddr=`. Проверки парсили не то.
3. **STALE ARP после `destroy`.** Проверка «MAC свободен» падала на остатке ARP-таблицы;
   заменена на проверку занятости MAC другой VM.

4. **Кириллица на VGA-консоли.** Русский текст отображался пустыми прямоугольниками:
   стандартный `Lat15` не содержит Cyrillic-глифов. Хук переключает консоль на
   `CyrSlav-Terminus16` и фиксирует это в `console-setup`.

5. **Отсутствующий `/opt/samohosting_installer` на свежей системе.** В быстром цикле каталог случайно
   создавал `push.sh`, поэтому хук падал только после установки из ISO. Теперь хук делает
   `install -d /opt/samohosting_installer` до записи файлов.

6. **deb822 и пустая строка.** `printf '\nEnabled: false'` создавал в `.sources` новый
   stanza без `Types` — apt падал с `Malformed stanza 2`. Теперь `Enabled: false`
   дописывается без пустой строки, а `pveversion` в ассертах опрашивается с ретраем.

Про предупреждение thin-pool: это не нехватка места для VM. `qm create` ругается на
**переподписку** тонких томов: суммарный заявленный размер всех thin-LV (957 GiB) больше
физического пула `pve/data` (816 GiB). Реально занято 70% пула, свободно ~242 GiB —
хватает примерно на шесть VM по 40 GB, а прогоны идут последовательно. `VFree 16 GiB`
в VG — это свободное место вне пула (root 96 GB + swap 8 GB + pool 816 GB), к диску VM
отношения не имеет. Действий не требует; следить за `Data%` пула.

## 10. Границы этого шага

Не проверяется и сознательно отложено:

- DHCP-режим и DHCP-резервации (сейчас статика из answer);
- ZFS/btrfs, swap-политики, `maxroot`/`maxvz`;
- матрица 8/16/32 GB и несколько NIC;
- Secure Boot (`pre-enrolled-keys=1`) и подпись ISO;
- офлайн-бандл и шаблоны LXC;
- поведение на bare metal с реальными NIC и GPU.

Всё это — следующие срезы и отдельные прогоны в `devlab`, а не повод усложнять S1.
