# Доступы и пароли приложений

## 1. Принцип

Все приложения делятся на два типа:

1. **Сервисы, у которых пароль/секрет появляется при установке** — его нужно забрать
   и показать пользователю. Сейчас это:
   - **qBittorrent** — helper-скрипт генерирует пароль и пишет его в
     `/root/qbittorrent.creds` внутри контейнера;
   - **SMB Share** — пользователя `samohosting` и пароль создаёт движок
     (гостевой доступ отключён);
   - **Uptime Kuma** — пароль нужен, чтобы заранее создать админа и мониторы
     (см. `docs/uptime-kuma.md`);
   - **ONLYOFFICE** — движок забирает URL документа-сервера и JWT-секрет из
     `/etc/onlyoffice/documentserver/local.json` (fallback:
     `/root/onlyoffice.creds`) и прописывает их в nextExplorer.
2. **Сервисы с первичной регистрацией** — аккаунт создаёт сам пользователь при
   первом входе. Их движок **не трогает**: Immich, Jellyfin, Runtipi, Dockge,
   nextExplorer. При открытии они показывают мастер/форму регистрации, как и
   задумано приложением.

## 2. Где хранятся пароли

Пароли хранятся **в одном месте — одном файле**:

```
/mnt/credentials/credentials.txt
```

Каталог `/mnt/credentials` создаётся на хосте PVE (`0755`, файл `0644`) и
монтируется **только** в контейнер nextExplorer (не в SMB-шару). На дашборде
пункт **«Пароли, IP-адреса и порты»** открывает этот файл через nextExplorer:

```
http://<nextexplorer-ip>:3000/open/credentials/credentials.txt
```

Формат файла — заголовок, строки с доступами без дублей, подсказка про SMB на
PVE-хосте, блок ONLYOFFICE с URL/JWT-секретом и инструкцией по отключению, а
также блок рекомендуемых IP-адресов и портов сервисов для закрепления на
сетевом оборудовании. Блоки разделены строками из `-` шириной 100 символов, название
блока стоит по центру:

```
Доступы Proxmox Samohosting Edition v 2.0

----------------------------------РЕКОМЕНДУЕМЫЕ IP-АДРЕСА И ПОРТЫ-----------------------------------
Рекомендуем закрепить на вашем сетевом оборудовании следующие адреса и порты:
Uptime Kuma — 192.168.1.201:3001
Jellyfin — 192.168.1.203:8096
SMB Share (Samba) — 192.168.1.209:445
ONLYOFFICE — 192.168.1.213:8083

-------------------------------------ПАРОЛИ.НЕ-ЗАБЫВАЕМ-СМЕНИТЬ-------------------------------------
qBittorrent: логин admin / пароль …  [http://…:8090]
Uptime Kuma: логин admin / пароль …  [http://…:3001]
SMB Share: пользователь samohosting / пароль …  [smb://…/smb_share]
ONLYOFFICE: URL http://<onlyoffice-ip>:8083 / JWT-секрет <hex>

------------------------------------------------SMB-------------------------------------------------
Для подключения SMB к PVE-хосту используйте логин и пароль из строки SMB Share.
На PVE-хосте для подключения SMB создан сервис selfhost-smb-mount.service.
Сменить логин/пароль SMB на PVE-хосте: nano /mnt/credentials/credentials.txt

Чтобы изменить пароль SMB Share:
1. Откройте Dockge Samba-CT: http://<samba-ip>:5001/compose/samba
2. Остановите контейнер samba.
3. Измените настройки: смените пароль в command (-u "samohosting;<пароль>") и сохраните.
4. Запустите стек.

---------------------------------------------ONLYOFFICE---------------------------------------------
ONLYOFFICE — сервер документов; URL и JWT-секрет выше можно
использовать для подключения других приложений
(переменные ONLYOFFICE_URL и ONLYOFFICE_SECRET).

Как отключить интеграцию ONLYOFFICE в nextExplorer:
1. Остановите и удалите контейнер ONLYOFFICE (CT <ctid>):
   pct stop <ctid>
   pct destroy <ctid>
2. В контейнере nextExplorer (CT <ne-ctid>) откройте /etc/nextExplorer/.env:
   pct exec <ne-ctid> -- nano /etc/nextExplorer/.env
3. Закомментируйте строки (добавьте # в начало):
   # ONLYOFFICE_URL=http://<onlyoffice-ip>:8083
   # ONLYOFFICE_SECRET=<hex>
   # ONLYOFFICE_LANG=ru
   # ONLYOFFICE_FORCE_SAVE=true
4. Перезапустите nextExplorer:
   pct exec <ne-ctid> -- systemctl restart nextexplorer
```

Блок «Рекомендуемые IP-адреса и порты» стоит в самом начале файла, сразу после
заголовка: с него пользователь начинает знакомство с доступами и переносит
адреса в резервации роутера. Список строится по установленным контейнерам/VM из
`containers.json` (сортировка по IP; порт берётся из URL/`APP_PORTS`, для
SMB Share — 445), поэтому после переноса сервиса на другой адрес он
обновляется при следующем запуске движка.

Сам URL и JWT-секрет нужны и для подключения других приложений к тому же
Document Server: в них указывают `ONLYOFFICE_URL` и `ONLYOFFICE_SECRET` (у
nextExplorer именно они записаны в `/etc/nextExplorer/.env`).

Копий в `/root` и отдельного JSON-файла нет — движок сам читает и пишет этот
же файл (парсит строки при повторном запуске, чтобы не перегенерировать
пароли Samba/Uptime Kuma; строки ONLYOFFICE перечитываются из контейнера).

## 3. Автоматическая связка ONLYOFFICE и nextExplorer

После установки обоих контейнеров движок (идемпотентно):

- читает JWT-секрет ONLYOFFICE из `local.json` и берёт URL
  `http://<onlyoffice-ip>:8083`;
- исправляет `PUBLIC_URL=http://<nextexplorer-ip>:3000` (upstream-скрипт
  nextExplorer пишет адрес без схемы);
- прописывает в `/etc/nextExplorer/.env`:

```
PUBLIC_URL=http://<nextexplorer-ip>:3000
ONLYOFFICE_URL=http://<onlyoffice-ip>:8083
ONLYOFFICE_SECRET=<hex>
ONLYOFFICE_LANG=ru
ONLYOFFICE_FORCE_SAVE=true
```

- перезапускает `nextexplorer`, только если файл изменился.

Если контейнер ONLYOFFICE удалён, его строка и инструкция убираются из
`credentials.txt` при следующем запуске движка; настройки в `.env` nextExplorer
при этом не трогаются — их отключают вручную по инструкции выше.

## 4. Что происходит при повторном запуске

- qBittorrent: пароль перечитывается из `/root/qbittorrent.creds` контейнера.
- Samba и Uptime Kuma: пароли берутся из уже записанных строк файла (если сервис
  уже настроен, они не перегенерируются).
- ONLYOFFICE: URL и JWT-секрет перечитываются из живого контейнера; связка с
  nextExplorer проверяется и при необходимости переписывается.
- Лишние приложения в файле не появляются — движок перезаписывает файл
  четырьмя разделами (`qBittorrent`, `Uptime Kuma`, `SMB Share`, `ONLYOFFICE`)
  и подсказками. Если контейнер приложения удалён, его строка убирается при
  следующем запуске движка (включая удалённую Uptime Kuma или ONLYOFFICE;
  ошибки при этом нет).

На экране завершения списка паролей нет — только подсказка «Пароли, IP-адреса и
порты: раздел на дашборде (nextExplorer)».

## 5. Проверено

Чистый прогон базового пресета: в единственном файле
`/mnt/credentials/credentials.txt` есть строки qBittorrent, Uptime Kuma,
SMB Share и ONLYOFFICE (URL и JWT-секрет), подсказка про
`nano /mnt/credentials/credentials.txt`, инструкция отключения и блок
«Рекомендуемые IP-адреса» со списком сервисов; в TUI после успешной установки
у приложений показывается IP, а на финальном экране — подсказка про пароли и
IP-адреса; вход
qBittorrent (204) и Samba (`smbclient`) подтверждён; Uptime Kuma с мониторами;
nextExplorer получает `ONLYOFFICE_URL`/`ONLYOFFICE_SECRET`, `/api/features`
показывает `onlyoffice.enabled=true`, а Jellyfin показывает мастер первого
запуска, nextExplorer — `requiresSetup=true`, Dockge — пустую таблицу
пользователей, Runtipi — регистрацию. Чистый E2E 20.12.2026: 9/9 приложений,
63/63 проверок `e2e-preset.sh`, создание `.docx` и скачивание его Document Server
по подписанному токену — HTTP 200 (6940 байт).
