# Каталог: реализация S2

Рабочий документ. Описывает, как из upstream получается `catalog.json`, как он
группируется и как проверяются пресеты. Исследование upstream — в `catalog-upstream.md`.

## 1. Файлы

```
catalog/build.py              # discover → normalize → group → validate → snapshot
catalog/mapping/groups.yaml   # тег → группа меню (порядок = приоритет)
catalog/presets.toml          # динамические пресеты (TOML, забираются по URL)
catalog/local-apps.toml       # приложения вне upstream (SMB Share ставит движок)
catalog/overrides.toml        # точечные правки ресурсов/флагов поверх upstream
catalog/snapshot/catalog.json # сгенерированный снапшот (руками не править)
```

`overrides.toml` применяется после разбора upstream-скриптов и до валидации:
сейчас там увеличен диск `silverbullet` с 2 до 4 GB (на 2 GB установка падала
с `ENOSPC`) и `kima-hub` с 20 до 35 GB (25 GB не хватило на распаковке
torch/essentia, 35 GB проверено успешно); при необходимости туда же добавляются
другие правки ресурсов или `privileged`. Неизвестный слаг в overrides — ошибка
`--strict`.

Запуск:

```bash
python3 catalog/build.py --upstream /tmp/opencode/ProxmoxVE --strict
```

`--strict` возвращает код 1, если есть проблемы (неизвестная группа, битые ресурсы,
пресет ссылается на несуществующий слаг).

## 2. Что извлекается

| Поле | Источник в `ct/*.sh` / `vm/*.sh` |
|---|---|
| `id` | имя файла без `.sh` |
| `name` | `APP="…"` |
| `type` | `ct` или `vm` |
| `upstream` | относительный путь скрипта |
| `tags` | `var_tags="${var_tags:-…}"`, нормализованные в нижний регистр |
| `resources.cores` | `var_cpu` |
| `resources.ram_mb` | `var_ram` |
| `resources.disk_gb` | `var_disk` |
| `privileged` | `var_unprivileged=0` |
| `os`, `os_version` | `var_os`, `var_version` (только если отличается от `debian` / `13`) |

Правило ресурсов: если в скрипте несколько веток (Debian/Alpine), берётся
**максимальное** значение — консервативно для fit-проверки. Если значения нет или оно
нечисловое — класс-дефолт (2 CPU / 1024 MB / 8 GB) и `estimated: true`.
Для VM-скриптов ресурсы читаются из `CORE_COUNT` / `RAM_SIZE` / `DISK_SIZE`
в `default_settings` (максимальное значение при нескольких ветках).
Сейчас оценочных 34 из 736.

ОС контейнера: движок по умолчанию ставит `debian` / `13`; для CT-приложений,
где upstream-скрипт явно задаёт другую ОС (например, `alpine-nextcloud` —
`alpine` / `3.24`, `alpine-*`, `npmplus`, Ubuntu-приложения), в снапшот пишутся
`os` и `os_version`, и движок передаёт их в `var_os` / `var_version`. Скрипты без
явного `var_os` (интерактивный выбор ОС) получают Debian 13, чтобы не было
интерактивного меню.

Пропускаются: базовые ОС (`debian`, `alpine`, `ubuntu`, `fedora`…, их `*-vm`),
служебные `add-*`, `clean-*`, `cron-*`, `pve-scripts-local`, а также CT-скрипты
удалённых/переименованных приложений без установочного `install/<slug>-install.sh`
и без addon-скрипта `tools/addon/<slug>.sh` (tombstone-обёртки upstream). Итого 31 пропуск.

## 3. Группировка

`catalog/mapping/groups.yaml` — упорядоченный список групп и тегов. Приложение
получает первую группу, с тегом которой пересекается. Порядок групп задаёт приоритет:
`photos → media → files → home → network → dev → monitoring → security →
productivity → infra → other`.

Неочевидные случаи заданы по слагу в `SLUG_GROUPS` внутри `build.py`
(например, `haos-vm → home`, `mikrotik-routeros → network`).
Всё, что не смапилось, честно попадает в «Другое» — 44 приложения (6%), их список
виден в снапшоте и ревьюится при обновлении upstream.

## 4. Снапшот

```json
{
  "schema": 1,
  "generated_at": "…",
  "upstream": {"repo": "community-scripts/ProxmoxVE", "commit": "bbbcf06", "commit_date": "2026-12-13"},
  "groups": [{"id": "media", "name": "Медиа", "apps": 148}],
  "presets": [{"id": "starter-lab", "apps": ["adguard", "…"], "resources": {"cores": 10, "ram_mb": 13824, "disk_gb": 48}}],
  "apps": [{"id": "jellyfin", "name": "Jellyfin", "type": "ct", "group": "media",
            "tags": ["media"], "privileged": false,
            "resources": {"cores": 2, "ram_mb": 2048, "disk_gb": 16, "estimated": false}}],
  "stats": {"apps": 736, "skipped": 31, "estimated": 34}
}
```

Снапшот детерминирован (кроме `generated_at`): одинаковый upstream-коммит даёт
одинаковый набор и порядок. Это основа для contract-тестов при обновлении пина.

## 5. Пресеты: динамические, вне ISO

Пресеты живут в одном файле `catalog/presets.toml` и забираются wizard'ом по ссылке.
Пересобирать ISO при изменении состава не нужно: правите файл в репозитории —
пользователь видит изменения при следующем старте wizard или по клавише `R`.

Формат — TOML: комментарии разрешены, правится прямо в веб-редакторе GitHub.

```toml
version = 1
updated = "2026-12-13"

[[preset]]
id = "starter-lab"                       # стабильный id, не менять без причины
name = "Домашняя лаборатория"            # как показывать в меню
pitch = "Базовый набор: DNS, фото, медиа, мониторинг и дашборд."
min_ram_gb = 8
recommended_ram_gb = 16
min_cores = 4
min_disk_gb = 128
apps = ["adguard", "immich", "jellyfin", "uptimekuma", "homepage"]
```

Правила:

- обязательны `id`, `name`, `apps`; остальное — подсказки для fit-проверки;
- **первый пресет считается рекомендованным** и показывается первым в меню;
- порядок `apps` не важен, зависимости разрешит движок;
- новый пресет — просто ещё один `[[preset]]`;
- удаление пресета из файла убирает его у пользователей, но не трогает уже установленное.

### 5.1 Как доставляется

| Шаг | Поведение |
|---|---|
| Источник | `[catalog] presets_url` в `build.toml` |
| Вшивание в ISO | сборка рендерит хук (`devlab/render-hook.py`): `@PRESETS_URL@` → URL, и хук пишет `/etc/samohosting_installer/presets.url` |
| Загрузка | `curl` при старте wizard и по `R`, через прокси, таймаут 8 с |
| Кэш | `/var/lib/samohosting_installer/presets.toml` — используется, если GitHub недоступен |
| Встроенная копия | `/opt/samohosting_installer/presets.toml` (из ISO) — последний фолбэк |
| Индикатор | подсказка на экране «Другие конфигурации»: «обновлены», «кэш», «встроенные» |

### 5.1.1 Как сменить ссылку

- **Для новых установок** — правите `build.toml`:

  ```toml
  [catalog]
  presets_url = "https://raw.githubusercontent.com/<you>/<repo>/main/presets.toml"
  ```

  затем пересобираете ISO: `bash devlab/build-iso.sh` (или `run.sh` для полного прогона).
  Сборка вызывает `catalog-render` хука и подставляет URL в ISO — руками ничего вшивать не нужно.

- **На уже установленной системе** — без ISO:

  ```bash
  echo "https://raw.githubusercontent.com/<you>/<repo>/main/presets.toml" \
    > /etc/samohosting_installer/presets.url
  ```

  и `R` в wizard. Это локальный override: следующий ISO его не перезапишет.

- **В быстром цикле** (VM без пересборки ISO): отрендерить хук и залить его вместо шаблона:

  ```bash
  python3 devlab/render-hook.py --out /tmp/hook.sh
  scp /tmp/hook.sh root@<ip>:/opt/samohosting_installer/app/install-firstboot.sh
  ```

Так пользователь с заблокированным GitHub всё равно получает рабочий набор,
а при появлении сети — актуальный.

### 5.2 Проверка изменений

- `catalog/build.py --strict` валидирует тот же файл: неизвестный слаг в `apps`
  или отсутствие `id/name` — ошибка сборки;
- в wizard после `R` меняется подпись пункта: «Пресет: Домашняя лаборатория (N прил.)» —
  видно, что подтянулось;
- горячая проверка: добавили `docker-vm` в файл → `R` → было 5, стало 6, ISO не менялся.

### 5.3 Текущие пресеты

| Пресет | Приложений | Сумма ресурсов |
|---|---|---|
| Домашняя лаборатория by samohosting.ru (id `samohosting-home`) | 9 | 17 CPU / 17 GB RAM / 82 GB |
| Домашняя лаборатория (алиас прежнего starter-lab) | 5 | 10 CPU / 13.5 GB RAM / 48 GB |
| Медиа-сервер | 7 | 16 CPU / 12 GB RAM / 52 GB |
| Разработчик | 4 | 6 CPU / 5.5 GB RAM / 26 GB |

Пресет `samohosting-home` — фирменный: он показывается первым пунктом меню и запускается
по таймеру. Пункт «Другие готовые типовые конфигурации» из меню убран (пока не
настраивается); в меню остались основной пресет, ручной выбор и консоль.
Immich временно убран из фирменного пресета на время отладки (ставится слишком долго).
В фирменный пресет добавлен `onlyoffice` (отдельный CT, порт 8083): движок сам
прописывает `ONLYOFFICE_URL`/`ONLYOFFICE_SECRET` и `PUBLIC_URL` в nextExplorer,
а URL и JWT-секрет выводит в `credentials.txt` (см. `docs/credentials.md`).
`homepage` (дашборд) входит в стартовый пресет; движок добавит его и в остальные.

## 6. Текущий результат

```
upstream bbbcf06, приложений 736 (735 upstream + samba), пропущено 31, оценочных 34
Фото 5 · Медиа 145 · Файлы 56 · Дом 52 · Сеть 81 · Разработка 91 ·
Мониторинг 43 · Безопасность 23 · Продуктивность 179 · Инфраструктура 17 · Другое 44
```

### 6.1 Локальные приложения

`catalog/local-apps.toml` добавляет приложения, которых нет в community-scripts.
Они попадают в снапшот с обычными полями (id, name, группа, ресурсы), поэтому
wizard, fit-проверка и ручной выбор работают с ними как с остальными.

Сейчас такое одно — `samba` (SMB Share): 2 CPU / 1024 MB / 4 GB, группа «Файлы».
Устанавливается не helper-скриптом, а кодом движка как стек внутри Dockge
(см. `docs/smb-share.md`).

## 7. Ограничения

- Описаний, лого и портов в скриптах нет — это добавит enrichment из JSON сайта
  (покрытие ~45%, см. `catalog-upstream.md`).
- Теги иногда врут или отсутствуют (23 приложения без тегов) — часть закрыта
  `SLUG_GROUPS`, остальное в «Другое».
- Ресурсы условных веток берутся по максимуму: для Alpine-варианта это завышение,
  но безопасное для fit-проверки.

## 8. Доставка в VM и дальше

- В лаборатории снапшот кладётся в `/var/lib/samohosting_installer/catalog.json` (scp/`push.sh`);
  wizard читает его при старте и по `R`.
- В ISO снапшот вшивается в firstboot-хук как fallback (сейчас ~262 КБ; общий рендер хука
  ~408 КБ, запас до лимита 1 MiB есть). При старте `run-wizard.sh` пытается обновить
  `/var/lib/samohosting_installer/catalog.json` по `build.toml [wizard].catalog_url`
  (с проверкой JSON); при недоступности остаётся встроенная копия.
- Для установленных систем свежий снапшот публикуется вместе с TUI/движком:
  `bash devlab/build-dist.sh` → `catalog.json` в `dist/` → GitHub.
- При обновлении upstream: бамп коммита в пине → `catalog/build.py --strict` → дифф
  снапшота (счётчики групп, список «Другое», стабильность слагов) → `build-dist.sh` →
  публикация на GitHub (без пересборки ISO) и/или новый ISO для fallback.

## 9. Дальше

1. Встроить снапшот в ISO (payload) и доставлять в VM через `push.sh`.
2. Экран пресетов: состав, требования, «изменить».
3. Экран категорий и приложений из снапшота, с ресурсами и типом.
4. Contract-тесты: счётчики групп, список «Другое», стабильность слагов между рефами.
