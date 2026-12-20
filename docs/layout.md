# Карта проекта: репозиторий и установленная система

Документ отвечает на вопрос «почему файлы проекта лежат не в одном каталоге».
Их действительно два уровня: **исходники** (этот хост) и **установленная система**
(VM или целевая машина). Это разные файловые системы и разные роли.

## 1. Репозиторий (хост разработки)

```
/opt/samohosting-iso-v2/
├── build.toml              # единственный конфиг сборки: имя, сеть, presets_url, URL-ы wizard
├── dashboard-config/       # шаблоны Dashy (conf.yml, conf2.yml) — источник для движка
├── icons/smbfolder.png     # иконка SMB-папки для дашборда
├── catalog/
│   ├── build.py            # discover → normalize → group → validate → snapshot
│   ├── mapping/groups.yaml # тег → группа меню
│   ├── presets.toml        # канонические пресеты (TOML)
│   └── snapshot/           # сгенерированный catalog.json (руками не править)
├── devlab/
│   ├── firstboot/          # шаблон хука, wizard-tui.py, install-engine.py, disk-picker.sh
│   ├── *.sh                # preflight, build-iso, build-dist, run, reset, push, assert,
│   │                       #   e2e-suite, e2e-preset, app-sweep
│   ├── render-answer.py    # build.toml → answer.toml
│   ├── patch-initrd.py     # патч /init в initrd: обёртка выбора диска
│   ├── render-hook.py      # build.toml → хук с URL, TUI, движком и каталогом
│   ├── wizard_dist.py      # рендер движка для хука и публикации на GitHub
│   └── out/                # артефакты прогонов: answer, hook, evidence, скриншоты
├── dist/                   # публикуемые артефакты для GitHub raw-URL (build-dist.sh)
│   ├── wizard-tui.py       # отрендеренный TUI (presets_url подставлен)
│   ├── install-engine.py   # отрендеренный движок (JS Kuma подставлен)
│   ├── catalog.json        # снапшот каталога
│   ├── presets.toml        # копия пресетов
│   ├── run-wizard.sh       # лаунчер (обновление по URL + запуск TUI)
│   ├── start-samohosting.sh # команда start-samohosting для PVE shell
│   └── remove-samohosting.sh # команда удаления Wizard с хоста
├── docs/
├── LICENSE                 # AGPL-3.0-or-later для кода проекта
├── NOTICE                  # уведомления третьих сторон (Proxmox, Community Scripts)
├── README.md
└── PROJECT_DESCRIPTION.md
```

ISO-образы лежат отдельно, в хранилище Proxmox: `/var/lib/vz/template/iso/`.

## 2. Установленная система (VM / целевая машина)

```
/opt/samohosting_installer/            # код, который поставляет ISO + обновления с GitHub
├── wizard-tui.py         # консольный wizard (fallback из ISO → свежий по tui_url)
├── install.py            # движок установки (fallback → свежий по engine_url)
├── run-wizard.sh         # обновление по URL + запуск TUI
├── presets.toml          # встроенная копия пресетов (fallback)
└── app/                  # копия firstboot-хука

/etc/samohosting_installer/            # конфигурация и локальные override
├── tui.url               # откуда брать wizard-tui.py
├── engine.url            # откуда брать install-engine.py
├── catalog.url           # откуда брать catalog.json
├── presets.url           # ссылка на актуальный presets.toml
├── proxy.url             # прокси (mode 0600)
└── console-font          # путь к шрифту консоли

/var/lib/samohosting_installer/        # изменяемое состояние
├── catalog.json          # снапшот каталога (fallback из ISO → свежий по catalog.url)
├── presets.toml          # кэш последней удачной загрузки пресетов
├── install-state.json    # состояние установки
├── backup/               # копии исходных apt/консольных файлов для remove-samohosting
└── containers.json, logs/

/usr/local/bin/start-samohosting          # команда запуска wizard
/usr/local/bin/remove-samohosting         # удаление Wizard и файлов установщика с хоста
/etc/systemd/system/selfhost-wizard-tui.service   # не enabled; запускается вручную/при первой установке
/root/selfhost-firstboot.done | .report     # маркер и отчёт хука
/var/log/selfhost-firstboot.log | selfhost-tui.log | samohosting_installer-update.log
```

## 3. Почему не один каталог

Стандартная раскладка Linux (FHS) разделяет три вещи с разным жизненным циклом:

| Что | Где | Переживает обновление ISO | Почему |
|---|---|---|---|
| Код | `/opt/samohosting_installer` | нет, заменяется | обновляется вместе с продуктом |
| Конфиг | `/etc/samohosting_installer` | да | URL, прокси, шрифт — пользовательские настройки |
| Состояние/кэш | `/var/lib/samohosting_installer` | да | каталог, журнал деплоя, кэш пресетов |

Если сложить всё в один каталог, обновление продукта затирало бы настройки и состояние,
а секреты (прокси) лежали бы рядом с кодом, доступным на чтение. Плюс systemd ожидает
юниты в `/etc/systemd/system`.

## 4. Что где менять

| Задача | Где |
|---|---|
| Состав пресетов для всех установок | `catalog/presets.toml` в репозитории → пересборка ISO |
| Состав пресетов на живой системе | `/opt/samohosting_installer/presets.toml` + `R` в wizard |
| Ссылка на пресеты в новых ISO | `build.toml` → `[catalog] presets_url` |
| Ссылки на TUI/движок/каталог в новых ISO | `build.toml` → `[wizard]` (`tui_url`, `engine_url`, `catalog_url`) |
| Ссылки на пресеты/файлы на живой системе | `/etc/samohosting_installer/{presets,tui,engine,catalog}.url` |
| Актуальные TUI/движок/каталог для установленных систем | файлы в GitHub-репозитории (сборка: `devlab/build-dist.sh`) |
| Прокси | `/etc/samohosting_installer/proxy.url` или `P` в wizard |
| Каталог приложений | генерируется `catalog/build.py`; в VM — `/var/lib/samohosting_installer/catalog.json` |
| Шрифт консоли | `/etc/samohosting_installer/console-font` |
| Параметры VM/сети установки | `build.toml` (identity, network, storage) |

## 5. Как файлы попадают в установленную систему

```
build.toml ──render-answer.py──► answer.toml
build.toml ──render-hook.py───► хук: URL-ы + fallback TUI/движка/каталога/пресетов
        (answer + хук) ──prepare-iso──► ISO
              + patch-initrd.py + disk-picker.sh ──xorriso──► ISO с экраном выбора диска
ISO ──установка──► VM: хук раскладывает /opt, /etc, /var и запускает run-wizard.sh
                         │
                         ├─► GitHub raw URL (tui_url/engine_url/catalog_url) ──► свежие файлы
                         └─► недоступно ──► встроенные fallback-копии

Публикация для GitHub: devlab/build-dist.sh ──► dist/
        (wizard-tui.py, install-engine.py, catalog.json, presets.toml,
         run-wizard.sh, start-samohosting.sh)
```

При разработке без ISO то же самое доставляется по SSH: `devlab/push.sh` (код),
`scp` (catalog.json), прогон хука (конфиг и юниты).

## 6. Частый вопрос

**«Я поправил файл в репозитории, а в VM ничего не изменилось».**
Так и должно быть: репозиторий и установленная система — разные копии. Правка в репозитории
влияет на **следующую сборку ISO** (а для `wizard-tui.py`, `install-engine.py`,
`catalog.json`, `presets.toml` — на установленные системы после `devlab/build-dist.sh` и
публикации по URL из `build.toml`). На живой системе правьте файлы в `/opt`, `/etc`,
`/var` (и нажимайте `R`), либо доставляйте их `push.sh`.
