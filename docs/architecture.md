# Архитектура: декомпозиция на блоки

Рабочий документ. Отвечает на вопрос «на какие модули делить проект и в каком порядке их собирать».
Источник требований — `PROJECT_DESCRIPTION.md` (v1.1). Документ не заменяет его, а фиксирует границы.

---

## 0. Ограничение окружения (влияет на всё)

Хост разработки: `aarch64` (Arch Linux ARM, Apple M3), KVM только для ARM.
Proxmox VE и `proxmox-auto-install-assistant` — x86-64.

Следствия:

| Что | Где гоняется | Время |
|---|---|---|
| Чистая логика: `catalog`, `planner`, `render`, схемы | локально + любой CI | секунды |
| Сборка ISO, `validate-answer` | amd64 (CI-раннер или контейнер) | минуты |
| Полная установка PVE (cold) | x86 + KVM, иначе TCG | минуты / часы |
| E2E с VM-приложениями | x86 + **nested** KVM | десятки минут |

**Главный вывод:** всё, что меняет целевой хост, изолируется в одном блоке (`engine`).
Всё остальное — чистые функции над JSON. Тогда ARM-хост разработчика не является проблемой.

Нужен хотя бы один x86-машина с VT-x/AMD-V (мини-ПК, старый ноутбук) как lab-раннер.
Локальная TCG-эмуляция — только smoke-тесты («загрузилось ли»).

---

## 1. Правило декомпозиции

Дробим по **границе отказа и темпу изменений**, а не по типу файлов.

- Дробим, если части падают по разным причинам и меняются с разной частотой.
  Пример: layout upstream-репозитория меняется еженедельно, наша fit-математика — по нашей политике.
- Не дробим, если части всегда меняются вместе и тестируются одним набором.
  Пример: `resolve` + `fit` + `ipam` — четыре файла одного блока `planner`.
- Запрещены модули-помойки: `utils`, `common`, `models`, `helpers`.
- Ориентир: ~15 блоков, 2–5 файлов внутри блока.
  Второй потребитель появился → выносим. До этого — нет.

---

## 2. Блоки

| # | Блок | Ответственность | Контракт | Зависит от |
|---|---|---|---|---|
| 0 | `contracts/` | JSON Schema: `app`, `plan`, `preset`, `state`, `journal`, `answer`. `pins.lock`: ISO sha256, версия ассистента, коммит community-scripts, id шаблонов, хеши wheel-ов | версионируемые схемы | — |
| 1 | `platform/pve/` | Артефакт исследования инсталлятора: матрица возможностей, эталонный answer, фикстуры `validate-answer`, известные баги | pinned версия → capability matrix | contracts |
| 2 | `catalog/` | upstream → `catalog.json`: `discover` → `normalize` → `enrich` (overlay) → `group` → `validate`. I/O только в `sync` | дерево/байты → `catalog.json` | contracts, platform |
| 3 | `planner/` | `resolve` (замыкание `requires`/`after`/`conflicts`), `fit` (вердикты), `ipam`, `order` (волны) | `(selection, catalog, facts)` → `plan.json` + `verdicts` | contracts, catalog |
| 4 | `render/` | `services.yaml` для Homepage, summary, `credentials.txt`; детерминированно | `plan` → файлы | contracts, planner |
| 5 | `host/` | `facts`: ядра/потоки, RAM, ARC, сторадж, virt, существующие гости. `netprobe`: ARP/ICMP-конфликты, применение статики в госте | хост → `facts.json` | contracts |
| 6 | `pve/` | Обёртки `pveam`/`pct`/`qm`/`pvesh`: шаблоны, создание/старт/статус/конфиг/удаление, storage-инфо | интенты → вызовы CLI | contracts |
| 7 | `upstream/` | `runner`: pinned-скрипты с pre-seeded `var_*`, детект промптов, таймауты, лог. `capability`: probe «умеет ли без TTY» | скрипт + параметры → лог + результат | contracts, pve |
| 8 | `health/` | HTTP/TCP/`pct exec`-пробы, таймауты, `ok`/`degraded`/`failed` | endpoint → статус | contracts |
| 9 | `store/` | `state` (атомарная запись), `journal` (JSONL), `lock` (flock, single-writer), курсор resume | события → состояние | contracts |
| 10 | `engine/` | **Единственный блок, меняющий хост.** gate → allocate → волны (параллелизм 2) → health → dashboard → summary. retry, failure policy, `repair`. Facade API | `plan.json` → journal + state | 3,4,5,6,7,8,9 |
| 11 | `wizard/` | `api` (state machine), `web` (Jinja2+HTMX), `tui`. Один процесс, два рендера одной модели | HTTP/консоль → команды engine | 10 |
| 12 | `cli/` | `selfhost status\|repair\|update\|catalog\|destroy` через тот же facade | argv → engine | 10 |
| 13 | `build/` | `fetch` (ISO + sha256), `answer` (build.toml → answer.toml + validate), `payload` (wheelhouse, units, snapshot, presets), `remaster`, `sign`, `repro` | `build.toml` + `pins.lock` → ISO + manifest | 0,1,2 |
| 14 | `devlab/` | `provision` (cold/base), `net` (slirp vs tap+dnsmasq), `console`, `assert`, `runner` (local/remote) | ISO → `evidence.json` | 1,13 |

`contracts` и `platform` — артефакты, а не библиотеки. Их изменение проходит ревью.

---

## 3. Граф зависимостей

```
contracts ──► platform/pve
    │
    ├──► catalog ──► planner ──► render
    │                   │
    │                   ▼
    ├──► host, pve, upstream, health, store ──► engine ──► wizard, cli
    │                                              ▲
    └──► build ────────────────────────────────────┘
                     devlab ──► (build, platform, engine)
```

### Инварианты (защищаются на ревью)

1. **Только `engine` меняет хост.** Wizard, CLI и build не вызывают `pct`/`qm`/`pvesh` напрямую.
2. **`planner` не знает про Proxmox.** Вход — `facts.json` и `catalog.json`. Fit-математика гоняется где угодно.
3. **Fit-gate пересчитывается внутри `engine` перед созданием**, а не доверяется UI.
4. **`catalog` и `planner` — чистые функции.** Вся сеть/диск/CLI — в адаптерах.

---

## 4. Процессная модель

- `selfhost-wizard-tui.service` — консольный UI на tty1 (curses); запускается только при
  первой установке (не в автозагрузке) или вручную командой `start-samohosting`; на обычном PVE
  ставится bootstrap-скриптом `start-install.sh`. `run-wizard.sh` перед
  стартом обновляет TUI/движок/каталог по URL из `/etc/samohosting_installer/*.url`
  (URL-ы приходят из `build.toml [wizard]`), с fallback на встроенные в ISO копии.
  Публикация обновлений для установленных систем — `devlab/build-dist.sh` + GitHub;
  смена источника — `build.toml` + пересборка ISO.
- `selfhost-deploy.service` — отдельный oneshot, стартует по подтверждению плана.
- Общение: `state.json` + `journal.jsonl` + `flock`.

Деплой не живёт внутри веб-процесса: перезагрузка страницы или падение uvicorn не убивают установку,
а UI перечитывает журнал и восстанавливает экран прогресса.

---

## 5. Порядок сборки: вертикальные срезы

| Срез | Содержание | Критерий выхода |
|---|---|---|
| S0 | `devlab` ставит стоковый PVE ISO в VM | консольный маркер «PVE загрузился» ловится автоматически |
| S1 | `build/answer` + firstboot-хук | unattended-установка + маркер firstboot |
| S2 | `catalog` на снапшоте 20–30 приложений + read-only страница | меню строится без сети |
| S3 | `planner` + `engine` + одно приложение (filebrowser) | контейнер жив, health `ok` |
| S4 | дашборд, пресет, прогресс из журнала | ссылка в `services.yaml` отвечает 200 |
| S5 | идемпотентный `repair`, инъекция отказа | повтор не дублирует; битое приложение не валит остальные |

До S1 UI не пишется. До S3 `catalog` может быть захардкоженным JSON.

---

## 6. `devlab`

### Режимы

- **`base`** — PVE установлен один раз, qcow2-снапшот `golden`. Итерации по firstboot/payload — секунды.
- **`cold`** — полная установка нашего ISO с нуля. Для install-path, воспроизводимости, релизных прогонов.

### Сеть

- **`slirp`** — user-mode, port-forward 8000/8006. Для разработки.
- **`tap` + bridge + dnsmasq** — для DHCP/ARP-конфликтов и проверки выдачи адресов. Только для сетевых тестов.

### Площадки (решение)

Три площадки, у каждой своя роль:

| Площадка | Роль | Почему именно она |
|---|---|---|
| этот Mac (aarch64) | быстрый цикл: `catalog`, `planner`, `render`, схемы, unit-тесты | секунды вместо часов; x86 тут только TCG, для полных прогонов непригоден |
| внешний Proxmox-лаб (x86) | S0–S5, матрица 8/16/32 ГБ, cold/base установки | снапшоты, `qm`/API и консоль уже есть — `devlab` не пишет свой гипервизорный слой |
| CI amd64 | сборка ISO, `validate-answer`, unit-тесты | детерминированно, без лабы |
| bare metal (1 шт., релиз) | USB-бот, реальные NIC/диск, Secure Boot, GPU | в VM невоспроизводимо |

`devlab.runner` имеет два бэкенда: `local` (чистая логика) и `proxmox` (создание вложенной PVE-VM через `qm`/API лабы).

### Требования к лабу

- **Nested virtualization включён.** VM-приложения внутри PVE требуют KVM в госте.
  Проверка: `/sys/module/kvm_intel/parameters/nested` = `Y` (Intel) или `kvm_amd` = `1`.
  Внутренняя VM создаётся с `--cpu host`, иначе KVM не поднимется.
- **Storage со снапшотами** (ZFS или LVM-thin) — основа режима `base`.
- **RAM:** 32–64 ГБ на лабе, чтобы держать матрицу 8/16/32 ГБ параллельно.
- **Console:** `--serial0 socket --vga serial0` для expect-ассертов по серийке.
- **Доступ из CI:** SSH/API-токен и стабильный маршрут (VPN). Иначе ночные прогоны умирают.

### Ловушки

1. **Сеть.** Внутренний PVE поднимает `vmbr0`; адреса контейнеров выдаёт DHCP, для изолированных тестов нужен dnsmasq.
   Наружу это выпускать нельзя: сетевые тесты — только на изолированном бридже без uplink,
   остальные — через NAT.
2. **`/dev/dri` внутрь вложенного PVE не прокидывается** — приложения с caveat «needs `/dev/dri`»
   проверяются только на bare metal.
3. **ZFS внутри вложенной VM** работает, но медленно; в матрице это отдельный, редкий прогон.

### Ассерты

Читать `state.json`/`journal.jsonl` по SSH, `pct list`, HTTP-пробы URL, diff `services.yaml`.
Результат — `evidence.json` (транскрипт консоли + список проверок).

---

## 7. `platform/pve`: что именно выяснить

1. Есть ли `--on-first-boot` в pinned-версии, что запускается и в каком окружении (сеть? root?).
2. Точные ключи `answer.toml`; что `validate-answer` ловит, а что пропускает молча.
3. `disk_list` vs `filter`; поведение на непустом диске.
4. ZFS-опции, swap, `mailto`, `root-ssh-keys`, статическая сеть.
5. Остаток места под payload; размер offline bundle.
6. Наличие сборки ассистента под arm64 (вероятно нет → сборка в amd64).

Каждый пункт закрывается фикстурой или тестом, а не абзацем в вики.

---

## 8. Чего сознательно не делаем

- БД/ORM — файлы и JSON.
- Очереди задач, брокеры, Celery.
- Плагинная система и абстракция «над любым гипервизором».
- Отдельный фронтенд-билд.
- Микросервисы; один Python-пакет, два systemd-юнита.
- Кластеризация, HA, multi-node.

---

## 9. Открытые вопросы

1. ~~Площадка для e2e~~ — решено: внешний Proxmox-лаб, бэкенд `proxmox` в `devlab`.
   Остаётся подвопрос: как лаб доступен из CI (VPN, адрес, токен).
2. Кто создаёт гостя: upstream-скрипт (предпочтительно) или движок. См. ADR-001.
3. Модель IP: DHCP-адрес, выданный при создании CT, фиксируется статикой в CT/net0 как истина (для защиты от перевыдачи — резервации DHCP). См. ADR-002.
4. Lifecycle root-пароля в answer-файле. См. ADR-006.
