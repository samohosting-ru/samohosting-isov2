# SMB Share: общая папка и торренты

## 1. Идея

Одна папка на хосте PVE, которую видят все нужные сервисы:

```
/mnt/smb_share          (host, 0777)
├── qBittorrent  → /mnt/smb_share            (путь загрузок)
├── Jellyfin     → /mnt/smb_share            (медиатека)
├── Dockge       → /mnt/smb_share
├── Samba (CT)   → /mnt/smb_share            (Docker + Dockge + стек samba)
├── Runtipi      → /mnt/smb_share
└── nextExplorer → /mnt/smb_share            (VOLUME_ROOT=/mnt)
```

Samba получает **свой отдельный CT**: Docker-LXC + addon Dockge + единственный
стек `samba`. Так контейнер можно целиком удалить, если SMB не нужен, а если
нужен — конфигурация стека редактируется через Dockge этого CT
(`http://<samba-ip>:5001/compose/samba`). Dockge из пресета — отдельный CT.

Проверено: файл, записанный по SMB с другого устройства, сразу виден в
qBittorrent, nextExplorer и на хосте; торренты qBittorrent попадают в шару.

## 2. Состав стека

```yaml
services:
  samba:
    restart: unless-stopped
    container_name: samba
    ports:
      - "139:139"
      - "445:445"
    volumes:
      - /mnt/smb_share:/share
    image: dockerhub.timeweb.cloud/dperson/samba
    command: -g "force user = root" \
             -u "samohosting;<пароль>" \
             -s "smb_share;/share;yes;no;no"
```

- `force user = root` — файлы по SMB создаются от того же uid, что у
  qBittorrent внутри LXC, поэтому торрент-клиент может их менять/удалять.
- Гостевой доступ **отключён** (`guest=no` в `-s`): подключаться нужно
  пользователем `samohosting` с паролем. В начале `compose.yaml` оставлен
  комментарий, как включить гостя: добавить `-g "map to guest = Bad User"` и
  заменить `smb_share;/share;yes;no;no` на `smb_share;/share;yes;no;yes`.
- Пароль генерируется при установке и лежит в единственном файле доступов:
  `/mnt/credentials/credentials.txt` (строка SMB Share).

Путь стека внутри Samba-CT — `/opt/stacks/samba/compose.yaml`
(`DOCKGE_STACKS_DIR=/opt/stacks` в addon-контейнере).

## 3. Что делает движок

Приложение `samba` в каталоге — локальное (нет в community-scripts),
описано в `catalog/local-apps.toml`. Установка:

1. выделяется отдельный CTID, создаётся базовый Docker-LXC (`ct/docker.sh`)
   с именем `samba-addon`;
2. внутрь ставится addon Dockge (`tools/addon/dockge.sh`);
3. создаётся `/mnt/smb_share` с правами `0777` и монтируется в Samba-CT;
4. пишется `/opt/stacks/samba/compose.yaml`, выполняется `docker compose up -d`;
5. проверяются контейнер `samba` и порт 445;
6. ссылки попадают в `containers.json`:
   - `url` — страница стека в Dockge Samba-CT
     `http://<samba-ip>:5001/compose/samba`;
   - `smb` — `smb://<samba-ip>/smb_share`.

Для `runtipi`, `dockge`, `jellyfin`, `samba`, `qbittorrent`, `nextexplorer` движок монтирует
`/mnt/smb_share` после установки (и при повторном прогоне, если запись уже
есть). qBittorrent дополнительно получает `save_path=/mnt/smb_share` правкой
`qBittorrent.conf` при остановленной службе (WebUI-пароль helper-скрипта
не совпадает с его же хешем, поэтому API не используем).

Адреса контейнеров после установки статические (`.200–.250`), поэтому
ссылки `smb://…` и страница стека в Dockge не меняются после перезагрузки.

## 4. Дашборд

- Пункт **SAMBA** из шаблона ведёт на страницу стека в Dockge Samba-CT
  (`http://<samba-ip>:5001/compose/samba` — веб-морда).
- Добавляется пункт **SMB Share (сеть)** с адресом `smb://<samba-ip>/smb_share`.
- Отдельный пункт Dockge ведёт в Dockge основного CT.
- Пункт **Веб-файл браузер** ведёт на nextExplorer, если он установлен.

## 5. Проверка

На хосте (CT samba — отдельный номер, например 203):

```bash
ls -ld /mnt/smb_share                      # 0777
pct config <CT samba> | grep mp            # mp0: /mnt/smb_share,mp=/mnt/smb_share
pct exec <CT samba> -- docker ps | grep samba   # healthy, 445/tcp
pct exec <CT samba> -- docker ps | grep dockge  # Dockge этого CT
smbclient -L <ip samba> -N                 # анонимно список шар не отдаётся
smbclient //<ip samba>/smb_share -N        # ожидается NT_STATUS_ACCESS_DENIED
smbclient //<ip samba>/smb_share -U 'samohosting%<пароль>' -c 'put /etc/hostname test.txt'
ls -l /mnt/smb_share/test.txt
```

В qBittorrent: `Настройки → Загрузки` — путь `/mnt/smb_share`.
