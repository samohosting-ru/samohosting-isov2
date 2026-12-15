# Быстрый цикл разработки без пересборки ISO

Рабочий документ. Отвечает на вопрос: как менять код приложения (wizard, engine, каталог,
шаблоны) и проверять его за секунды, не собирая ISO и не переустанавливая PVE.

Сборка ISO + холодная установка — ~3–4 минуты. Это нормально для релизной проверки и
совсем не годится для итераций по коду. Поэтому цикл разбит на три уровня по цене.

## 1. Три уровня

| Уровень | Что меняем | Как проверяем | Время |
|---|---|---|---|
| **A. Логика и UI на хосте** | catalog, planner, render, шаблоны wizard | `uvicorn --reload` на хосте, `pct`/`qm` заменены заглушками | секунды |
| **B. Интеграция в VM** | код приложения, каталог, пресеты, юниты | `reset.sh` + `push.sh` (rsync + restart) | ~10–15 с |
| **C. Полный прогон** | answer-файл, firstboot-хук, пины, упаковка | `run.sh --force`: сборка ISO + установка с нуля | ~4 мин |

Правило: **ISO пересобирается только на уровне C.** Всё, что лежит в `payload/` и
`catalog/` как файлы, на уровнях A и B доставляется по SSH.

## 2. Уровень A — без VM вообще

Чистые блоки (`catalog`, `planner`, `render`) по архитектуре не знают про Proxmox:
на вход JSON, на выход JSON. Их гоняем прямо на хосте:

```bash
python3 -m pytest tests/ -q
uvicorn wizard.app:app --reload --port 8001
```

Для UI-итераций подставляем фейковый `pct`/`qm` (каталог со скриптами-заглушками первым
в `PATH`), чтобы экраны и переходы состояний работали без реальных контейнеров.
Это самый быстрый цикл: правка → сохранение → браузер сам перезагрузил страницу.

## 3. Уровень B — VM как расходник

Один раз ставим VM с ISO и фиксируем снапшот `golden`. Дальше VM — расходный материал:
откат к `golden` дешевле, чем аккуратно чинить состояние после теста.

```bash
bash devlab/base.sh        # один раз: install (если нужно) + qm snapshot golden
bash devlab/reset.sh       # откат к golden + ожидание SSH   (~10 с)
bash devlab/push.sh        # rsync payload/ → /opt/samohosting_installer/app + restart (~3 с)
```

`push.sh` принимает любой каталог и переопределяется переменными:

```bash
bash devlab/push.sh wizard/
APP_UNIT=selfhost-deploy.service APP_DEST=/opt/samohosting_installer bash devlab/push.sh payload/
# HEALTH_URL задаётся явно, если нужен HTTP-healthcheck
bash devlab/push.sh
```

Если сервиса ещё нет, `push.sh` просто доставляет файлы и пишет, что перезапускать нечего.

### 3.1 Итерации по firstboot-хуку

Хук вшит в ISO и штатно выполняется один раз. Чтобы не пересобирать ISO:

```bash
bash devlab/push.sh devlab/firstboot/
ssh -i devlab/keys/devlab_ed25519 root@192.168.1.240 \
  'rm -f /root/selfhost-firstboot.done && bash /opt/samohosting_installer/app/install-firstboot.sh'
```

Это те же действия, что делает `proxmox-first-boot`, только без установки. Полный прогон
с хуком из ISO нужен на уровне C — чтобы поймать ошибки упаковки (shebang, лимит 1 MiB).

Консольный TUI и движок лежат отдельными файлами `devlab/firstboot/wizard-tui.py` и
`devlab/firstboot/install-engine.py`; хук — шаблон, который вшивает их (и fallback
снапшота каталога/пресетов) и подставляет URL-ы из `build.toml`. Хук создаёт
`/opt/samohosting_installer/{wizard-tui.py,install.py,run-wizard.sh}` и
`selfhost-wizard-tui.service`. После повторного прогона хука сервис перезапускается,
а результат видно снимком: `bash devlab/screenshot.sh tui`.

Для быстрого цикла без ISO отрендерите хук вручную:

```bash
python3 devlab/render-hook.py --out /tmp/hook.sh
scp /tmp/hook.sh root@<ip>:/opt/samohosting_installer/app/install-firstboot.sh
ssh root@<ip> 'rm -f /root/selfhost-firstboot.done && bash /opt/samohosting_installer/app/install-firstboot.sh'
```

### 3.2 Итерации по каталогу и пресетам

Каталог и пресеты — обычные файлы. Во время разработки они лежат в `catalog/` на хосте,
`push.sh` доставляет их в VM, а wizard читает локальный путь.
Снапшот каталога теперь вшивается в хук как fallback, но на уровне B его по-прежнему
можно обновлять через `push.sh`/`catalog.url` без пересборки ISO.

### 3.3 Доставка wizard/движка через GitHub (без ISO)

`build.toml [wizard]` задаёт URL-ы `tui_url`, `engine_url`, `catalog_url` (и
`[catalog] presets_url`). Хук пишет их в `/etc/samohosting_installer/*.url`, а
`run-wizard.sh` при каждом старте сервиса и `wizard-tui.py` перед установкой движка
забирают свежие файлы по этим URL с проверкой синтаксиса/JSON и fallback на встроенные
копии. Обновление движка перед установкой идёт в отдельном процессе
(`wizard-tui.py --refresh-and-launch`), чтобы TUI сразу переключался на экран прогресса
и не блокировался на таймаутах сети. Журнал — `/var/log/samohosting_installer-update.log`.

Публикация файлов в GitHub-репозиторий:

```bash
bash devlab/build-dist.sh
# dist/{wizard-tui.py,install-engine.py,catalog.json,presets.toml,run-wizard.sh,samohosting-wizard.sh}
```

Четыре файла кладутся в корень ветки, на которую указывают URL-ы. После этого правки
TUI/движка/каталога/пресетов доезжают до установленных систем рестартом
`selfhost-wizard-tui` (или перезагрузкой) и перед следующей установкой — без пересборки ISO.
Смена репозитория/ветки — это правка `build.toml` + пересборка ISO (новые `.url`).

Тест доставки на VM: отдать `dist/` локальным HTTP-сервером,
отрендерить хук с `--tui-url/--engine-url/--catalog-url` на него, прогнать хук и
проверить маркеры в файлах + `/var/log/samohosting_installer-update.log`; затем
вернуть боевые URL и перезапустить хук.

## 4. Что всё-таки требует пересборки ISO

| Изменение | Почему нужен ISO |
|---|---|
| `build.toml` (hostname, сеть, ФС, диск) | значения вшиваются в `answer.toml` |
| `devlab/firstboot/*` | файл кладётся в ISO ассистентом (лимит 1 MiB, shebang); сюда же входят встроенные fallback-копии TUI/движка/каталога. Правки без пересборки — через публикацию `build-dist.sh` и URL из `build.toml` |
| systemd-юниты и упаковка payload | проверяется установка, а не только код |
| пины (`pins.lock`), версия PVE, каталог-снапшот | это содержимое образа |
| офлайн-бандл | по определению часть ISO |

Всё остальное — уровни A/B.

## 5. Ограничения и гигиена

- `golden` — чистая база после S1 (PVE + firstboot). Не «донастраивать» её вручную:
  любые эксперименты живут до первого `reset.sh`.
- Снапшот на thin-LVM дешёвый, но не бесплатный: старые снапшоты занимают место в пуле,
  следить за `lvs -o lv_name,data_percent pve`.
- После `qm rollback` SSH-ключи и host keys те же, конфликтов known_hosts нет (ключ идёт
  из `devlab/keys`, `UserKnownHostsFile=/dev/null`).
- Уровень C обязателен перед мержем изменений в `answer`/хук/пины и перед релизом.

## 6. Метрики

| Действие | Время |
|---|---|
| `reset.sh` (rollback + boot + SSH) | ~22 с |
| `push.sh` (rsync кода + restart + health) | ~0,6 с (маленький каталог) |
| Полный `run.sh --force` (ISO + install + проверки) | ~3,5–4 мин |

Отсюда практическое правило: 20–30 итераций по коду за то же время, что один полный прогон.
