# Uptime Kuma: автодобавление мониторов

## 1. Что делает движок

После установки всех приложений (и перед сборкой дашборда) движок настраивает
Uptime Kuma автоматически:

1. **База данных.** Uptime Kuma 2.x при первом старте показывает мастер выбора
   БД и не поднимает socket.io. Движок пишет
   `/opt/uptime-kuma/data/db-config.json` (`{"type":"sqlite"}`) и перезапускает
   `uptime-kuma`. Проверка готовности — handshake `/socket.io/?EIO=4&transport=polling`
   (должен начинаться с `0{`, а не с HTML).
2. **Админ.** Если в базе нет пользователей, создаётся `admin` со случайным
   паролем (`Kuma-…`), пароль сохраняется в
   строке Uptime Kuma в `/mnt/credentials/credentials.txt`.
3. **Мониторы.** Через socket.io API (`setup` → `login` → `getMonitorList` →
   `add`) добавляются проверки для всех установленных сервисов:
   - HTTP-мониторы всех приложений с URL (Immich, Jellyfin, Runtipi, Dockge,
     nextExplorer, qBittorrent, Dashy, сам Uptime Kuma);
   - TCP-монитор **SMB Share (445)** на IP Dockge-контейнера;
   - HTTPS-монитор **Proxmox VE** (`https://<хост>:8006`, игнор самоподписанного).

   Параметры: интервал 60 с, 2 повтора, принимать коды `200-399`, `ignoreTls`.
4. **Идемпотентность.** Повторный запуск сверяет существующие проверки по URL
   (или `hostname:port`) и ничего не дублирует: в логе
   `logs/uptimekuma-monitors.log` будет `добавлено 0`.

Скрипт настройки — `devlab/firstboot/uptime-kuma-monitors.js`, он встраивается
в движок при рендере хука (`render-hook.py`, плейсхолдер `@KUMA_MONITORS_JS@`).
Используется `socket.io-client` из самого контейнера Uptime Kuma; транспорт —
`polling` (websocket режется проверкой Origin).

## 2. Проверено

- чистый прогон: создан админ, добавлено 10 мониторов;
- повторный запуск: `добавлено 0`, в БД осталось 10;
- в БД идут heartbeat'ы (20 записей через минуту после настройки);
- вход в веб-интерфейс: `admin` + пароль из `/mnt/credentials/credentials.txt`.

## 3. Если пользователь уже настроил Uptime Kuma сам

`db-config.json` не перезаписывается, если уже есть. Скрипт пытается войти под
`admin` с паролем из `/mnt/credentials/credentials.txt`; при неудаче установка не падает —
ошибка пишется в `logs/uptimekuma-monitors.log`, остальные шаги продолжаются.
