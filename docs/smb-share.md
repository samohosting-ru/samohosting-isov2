# SMB Share: общая папка и торренты

## 1. Идея

Данные общей папки лежат **не на корне PVE-хоста**, а в отдельном томе Samba-CT
на `local-lvm`. Доступ к ним другие CT получают по SMB (CIFS):

```
Samba CT 204
  /srv/smb_share                ← том local-lvm 32G (vm-204-disk-1)
      │ bind внутри Docker-контейнера
      ▼
  samba:/share                  ← dperson/samba, порт 445
      │ SMB //<samba-ip>/smb_share
      ▼
PVE host /mnt/smb_share         ← CIFS-монт (selfhost-smb-mount.service)
      │ bind-пропагация Proxmox
      ▼
CT 200/202/203/205/206          ← /mnt/smb_share внутри CT виден как cifs
├── Jellyfin     → /mnt/smb_share            (медиатека)
├── qBittorrent  → /mnt/smb_share            (путь загрузок)
├── Dockge       → /mnt/smb_share
├── Runtipi      → /mnt/smb_share
└── nextExplorer → /mnt/smb_share            (VOLUME_ROOT=/mnt)
```

Дополнительно nextExplorer показывает локальную папку самого CT 205:

```
/mnt/nextExplorer_CT_local_folder            ← обычный каталог в CT 205
```

nextExplorer сам сканирует `VOLUME_ROOT=/mnt` и показывает её как volume; никаких
bind-монтов/симлинков/сервисов для неё не создаётся.

Samba получает **свой отдельный CT**: Docker-LXC + addon Dockge + единственный
стек `samba`. Так контейнер можно целиком удалить, если SMB не нужен, а если
нужен — конфигурация стека редактируется через Dockge этого CT
(`http://<samba-ip>:5001/compose/samba`). Dockge из пресета — отдельный CT.

## 2. Состав стека

```yaml
services:
  samba:
    restart: always
    container_name: samba
    ports:
      - "139:139"
      - "445:445"
    volumes:
      - /srv/smb_share:/share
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

## 3. Автозапуск и ретраи Samba

Внутри Samba-CT включён `selfhost-samba-stack.service`
(`/usr/local/sbin/selfhost-samba-stack-up.sh`):

- запускает стек при загрузке CT;
- проверяет, запущен ли контейнер `samba`;
- если контейнер остановлен/упал — делает `docker compose up -d` с ретраями
  каждые 5 секунд;
- после восстановления продолжает периодически проверять состояние.

## 4. Монтирование SMB на хост

Прямой `mount -t cifs` внутри unprivileged LXC на ядре PVE возвращает
`Operation not permitted` даже с `features: mount=cifs`. Поэтому CIFS-клиент
работает на хосте, а в CT попадает через bind-пропагацию `/mnt/smb_share`.

- `/etc/samohosting_installer/smb-share.credentials` (`0600`) — логин/пароль
  `samohosting` для CIFS;
- `/usr/local/sbin/selfhost-smb-mount.sh` — скрипт монтирования/ретраев;
- `/etc/systemd/system/selfhost-smb-mount.service` — включённый systemd-сервис;
- `/var/log/selfhost-smb-mount.log` — лог переходов состояний.

Скрипт раз в 15 секунд проверяет `findmnt --mountpoint /mnt/smb_share`:

- если это `cifs` и `timeout 5 ls /mnt/smb_share` проходит — спит;
- если CIFS-монт устарел/не отвечает — `umount -l /mnt/smb_share` и повторный
  `mount -t cifs //<samba-ip>/smb_share /mnt/smb_share` с опциями
  `credentials=...,vers=3.0,uid=0,gid=0,file_mode=0777,dir_mode=0777,soft,iocharset=utf8`;
- при недоступной Samba — пишет запись в лог и повторяет через 5 секунд.

Если Samba-CT/Samba-контейнер недоступны, `/mnt/smb_share` остаётся пустым
каталогом на хосте: CT всё равно стартуют. Когда Samba возвращается, хост
перемонтирует CIFS, и смонтированная шара появляется внутри уже работающих CT
без их перезапуска.

## 5. Что делает движок

Приложение `samba` в каталоге — локальное (нет в community-scripts),
описано в `catalog/local-apps.toml`. Установка:

1. выделяется отдельный CTID, создаётся базовый Docker-LXC (`ct/docker.sh`)
   с именем `samba-addon`;
2. внутрь ставится addon Dockge (`tools/addon/dockge.sh`);
3. в Samba-CT добавляется отдельный том `local-lvm` (по умолчанию 32 GB,
   `SELFHOST_SHARE_VOLUME_GB`) с точкой `/srv/smb_share`;
4. пишется `/opt/stacks/samba/compose.yaml`, выполняется `docker compose up -d`;
5. включается `selfhost-samba-stack.service`;
6. проверяются контейнер `samba` и порт 445;
7. на хосте включается `selfhost-smb-mount.service` и CIFS-монт
   `//<samba-ip>/smb_share` в `/mnt/smb_share`; IP Samba-CT сервис берёт из самого
   контейнера по CTID при каждом монтировании (адрес выдаёт DHCP);
8. ссылки попадают в `containers.json`:
   - `url` — страница стека в Dockge Samba-CT
     `http://<samba-ip>:5001/compose/samba`;
   - `smb` — `smb://<samba-ip>/smb_share`.

Для `runtipi`, `dockge`, `jellyfin`, `qbittorrent`, `nextexplorer` движок
монтирует `/mnt/smb_share` хоста в CT (`mp0`), уже поверх CIFS-монта. Сам
Samba-CT хостовый `/mnt/smb_share` не монтирует. qBittorrent дополнительно
получает `save_path=/mnt/smb_share` правкой `qBittorrent.conf` при
остановленной службе.

Адрес контейнеров выдаёт DHCP-сервер сети при создании CT, затем движок фиксирует
его статикой (в `net0` и `/etc/network/interfaces`), поэтому ссылки `smb://…` и
страница стека в Dockge не меняются после перезагрузки. CIFS-монт хоста всё равно
определяет текущий IP Samba-CT по CTID перед каждым монтированием. Для защиты от
повторной выдачи адреса роутером после истечения аренды рекомендуется DHCP-резервация
по MAC (`pct config <CT> | grep hwaddr`).

## 6. Дашборд

- Пункт **SAMBA** из шаблона ведёт на страницу стека в Dockge Samba-CT
  (`http://<samba-ip>:5001/compose/samba` — веб-морда).
- Добавляется пункт **SMB Share (сеть)** с адресом `smb://<samba-ip>/smb_share`.
- Отдельный пункт Dockge ведёт в Dockge основного CT.
- Пункт **Веб-файл браузер** ведёт на nextExplorer, если он установлен.

## 7. Проверка

```bash
# Том данных внутри Samba-CT на local-lvm
pct config <CT samba> | grep -E '^mp'
# ожидается: mpN: local-lvm:vm-<id>-disk-N,mp=/srv/smb_share,size=32G
pct exec <CT samba> -- docker ps | grep samba   # healthy, 445/tcp
pct exec <CT samba> -- systemctl is-active selfhost-samba-stack.service

# CIFS-монт на хосте
findmnt /mnt/smb_share -o SOURCE,FSTYPE        # //<ip>/smb_share cifs
systemctl is-active selfhost-smb-mount.service
tail -n 20 /var/log/selfhost-smb-mount.log

# Внутри потребителя (например CT nextExplorer)
pct exec <CT> -- sh -c 'df -hT /mnt/smb_share; findmnt /mnt/smb_share -o SOURCE,FSTYPE'
# виден cifs //<samba-ip>/smb_share, размер тома шары (32G), а не корня PVE

# nextExplorer: локальная папка CT как volume
pct exec <CT nextExplorer> -- ls -ld /mnt/nextExplorer_CT_local_folder
```

Проверка пароля SMB:

```bash
smbclient -L <ip samba> -N                 # анонимно список шар не отдаётся
smbclient //<ip samba>/smb_share -N        # ожидается NT_STATUS_ACCESS_DENIED
smbclient //<ip samba>/smb_share -U 'samohosting%<пароль>' -c 'put /etc/hostname test.txt'
```

В qBittorrent: `Настройки → Загрузки` — путь `/mnt/smb_share`.
