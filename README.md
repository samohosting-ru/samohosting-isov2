<img width="1280" height="720" alt="start samohosting2" src="https://github.com/user-attachments/assets/20b3b4dc-b3ec-4c18-bb22-2b944007d693" />



# Proxmox Selfhosting Edition ISO v2

Загрузочный образ, который превращает голый x86-64 сервер в готовый домашний
сервер Proxmox VE за один заход: unattended-установка Proxmox VE, консольный
wizard на русском, каталог Community Helper Scripts, проверка ресурсов,
автоматическая установка LXC-контейнеров, SMB-папка, дашборд и файл с паролями.

Проект не связан с Proxmox Server Solutions GmbH; см. раздел «Лицензия» и `NOTICE`.

## Что умеет

- Автоустановка Proxmox VE из ISO без ввода параметров (answer-файл + firstboot-хук).
- Консольный wizard на tty1: фирменный пресет «Домашняя лаборатория by samohosting.ru»,
  ручной выбор приложений из каталога (736 приложений), поиск, проверка ресурсов (fit-gate).
- Установка приложений через pinned-скрипты `community-scripts/ProxmoxVE` (без форка),
  LXC-контейнеры и VM через `qm`, параллельный движок, идемпотентный повтор.
- Отдельный контейнер SMB Share (гостевой доступ отключён), готовые compose-шаблоны
  Dockge для страницы conf2, дашборд Dashy, мониторинг Uptime Kuma,
  единый файл паролей в nextExplorer.
- Обновление wizard, движка, каталога и пресетов с GitHub по URL из `build.toml`
  без пересборки ISO (в ISO всегда лежит офлайн-fallback).

## Структура

| Путь | Назначение |
|---|---|
| `build.toml` | параметры сборки: имя, сеть, диск, пароль root, URL-ы wizard/каталога |
| `catalog/` | генератор каталога, маппинг групп, пресеты, снапшот `snapshot/catalog.json` |
| `dashboard-config/` | конфиги Dashy `conf.yml` и `conf2.yml`, `icons/` — иконки для дашборда |
| `devlab/` | сборка ISO, firstboot-хук, движок `install-engine.py`, TUI `wizard-tui.py`, лаб-обвязка |
| `dist/` | публикуемые артефакты для GitHub raw-URL (`build-dist.sh`) |
| `docs/` | архитектура, установка, тестирование, сервисы и эксплуатация |
| `PROJECT_DESCRIPTION.md` | требования и definition of done |

Подробности — в `docs/architecture.md`, `docs/layout.md`, `docs/automated-vm-install.md`,
`docs/testing.md`, `docs/catalog.md`.

## Запуск wizard на обычном Proxmox VE

На машине, где уже стоит Proxmox VE из стандартного ISO, wizard можно поставить и
запустить одной командой (из root shell PVE):

```bash
curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash
```

Скрипт скачивает из этого репозитория TUI, движок, каталог и пресеты, создаёт
systemd-юнит и команды `start-samohosting` и `remove-samohosting`, но не включает
автозагрузку и не запускает его сам. После установки wizard запускается командой
`start-samohosting` в PVE shell — в SSH/Web GUI Shell интерфейс открывается прямо в текущем
терминале.
При установке из нашего ISO wizard автоматически показывается только на первом запуске;
после перезагрузки на tty1 остаётся штатный PVE-login, повторно — `start-samohosting`.

Удалить Wizard и служебные файлы установщика с хоста (контейнеры, VM и сервисы
остаются) можно командой `remove-samohosting` (см. `docs/remove-samohosting.md`):

```bash
remove-samohosting            # подтверждение y/N
remove-samohosting --dry-run  # только показать план
remove-samohosting --yes      # без вопроса
```

## Сборка и проверка

Сборка ISO рассчитана на хост Proxmox VE с установленным
`proxmox-auto-install-assistant` (см. `devlab/preflight.sh`).

```bash
# проверить окружение
bash devlab/preflight.sh

# собрать ISO (answer + отрендеренный firstboot-хук + официальный Proxmox VE ISO)
bash devlab/build-iso.sh

# полный лабораторный прогон в VM: сборка ISO + установка + ассерты
bash devlab/run.sh --force

# автотест консольного TUI на лабораторной VM
bash devlab/ui-test.sh
```

Параметры заданы в `build.toml` и `devlab/config.sh`. В `build.toml`
по умолчанию стоит фиксированный пароль root `samohosting`, сеть по DHCP и универсальный
выбор диска `[storage].disk = "auto"`. Перед установкой образ проверяет наличие IPv4 по
DHCP и показывает его на экране выбора диска; без адреса установка останавливается с
предупреждением (не продолжает с `0.0.0.0`). После проверки сети показывается предупреждение
о стирании диска с кнопкой «Продолжить»; если внутренних дисков несколько — предлагает
выбрать нужный (по умолчанию SATA SSD, затем NVMe, SATA HDD, virtio). После подтверждения
показывается напоминание: первая часть установки ОС, затем ПК выключается; нужно вынуть
установочную флешку и включить ПК для продолжения установки (кнопка «Понял, начинаем
установку!»). Для фиксированного
диска без выбора укажите его имя, например `"sda"` или `"nvme0n1"`.
Приватный SSH-ключ лаборатории создаётся локально в `devlab/keys/` и в репозиторий
не попадает (каталог в `.gitignore`).

## Обновление wizard и движка через GitHub

`build.toml` содержит URL-ы:

- `[wizard]` → `tui_url`, `engine_url`, `catalog_url`;
- `[catalog]` → `presets_url`.

Они указывают на файлы в `dist/` этой ветки GitHub. После изменения
`devlab/firstboot/wizard-tui.py`, `devlab/firstboot/install-engine.py` или каталога:

```bash
bash devlab/build-dist.sh   # обновит dist/ (отрендерит TUI/движок, проверит файлы)
git add dist && git commit -m "Update wizard dist" && git push
```

Установленные системы подхватят свежие файлы при следующем запуске TUI
и перед установкой (обновление движка идёт в отдельном процессе, не блокируя экран
прогресса); при недоступности GitHub используется встроенная в ISO копия.
Смена репозитория/ветки — правка URL-ов в `build.toml` и пересборка ISO.

## Лицензия

Код проекта распространяется под **GNU Affero General Public License v3.0 or later**
(SPDX: `AGPL-3.0-or-later`), полный текст — в [`LICENSE`](LICENSE).

Уведомления о сторонних компонентах и товарных знаках — в [`NOTICE`](NOTICE):

- Proxmox VE распространяется под AGPL-3.0-or-later (© Proxmox Server Solutions GmbH);
- Proxmox VE Helper-Scripts (`community-scripts/ProxmoxVE`) — под MIT
  (© 2021–2026 tteck | community-scripts ORG); скрипты не форкаются и не изменяются;
- остальные пакеты сохраняют собственные лицензии.

«Proxmox» — товарный знак Proxmox Server Solutions GmbH. Проект независимый
и не является официальным продуктом Proxmox.
