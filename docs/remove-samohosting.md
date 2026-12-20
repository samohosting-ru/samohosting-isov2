# Удаление Wizard с хоста: команда `remove-samohosting`

## 1. Назначение

После установки Wizard на PVE-хосте остаются его служебные файлы. Команда
`remove-samohosting` убирает Wizard и всё, что установщик добавил на хост, чтобы
вернуть Proxmox VE к чистому состоянию. **Контейнеры, VM, их диски, данные и
рабочие сервисы при этом не трогаются.**

Команда ставится:

- при установке из нашего ISO (firstboot-хук кладёт её в `/usr/local/bin`);
- на обычном PVE скриптом `start-install.sh` (вместе с `start-samohosting`).

## 2. Использование

```bash
remove-samohosting            # показать план и спросить подтверждение (y/N)
remove-samohosting --yes      # удалить без вопроса
remove-samohosting --dry-run  # только показать, что будет удалено
remove-samohosting --help
```

Если команда запущена не из терминала, требуется `--yes`. Во время активной
установки (движок `install.py` ещё работает) команда откажется запускаться.

После успешного удаления команда удаляет и саму себя — на хосте не остаётся
файлов установщика. Чтобы снова поставить Wizard:

```bash
curl -fsSL https://raw.githubusercontent.com/samohosting-ru/samohosting-isov2/main/start-install.sh | bash
```

## 3. Что удаляется

- `selfhost-wizard-tui.service`: остановка, disable, сброс failed-состояния и
  удаление юнита `/etc/systemd/system/selfhost-wizard-tui.service` (и symlink в
  `multi-user.target.wants`, если был);
- процессы `wizard-tui.py` / `run-wizard.sh`, если TUI был запущен вручную с консоли;
- `/opt/samohosting_installer` — код TUI, движок, лаунчер, встроенные пресеты и
  вспомогательные заглушки;
- `/var/lib/samohosting_installer` — состояние установки, `containers.json`,
  кэш каталога/пресетов, логи, конфиги дашборда, ключ Kuma и резервные копии
  firstboot-хука;
- `/etc/samohosting_installer/*` — URL-ы обновлений, `proxy.url`, `ip.base`,
  `ip.pool`, `domain`, `console-font` и прочие настройки Wizard;
- `/usr/local/bin/start-samohosting`, `/usr/local/bin/remove-samohosting` и
  старые имена команд (`start-install`, `samohosting-wizard`);
- `/root/selfhost-firstboot.done`, `/root/selfhost-firstboot.report`;
- `/var/log/selfhost-firstboot.log`, `/var/log/selfhost-tui.log`,
  `/var/log/samohosting_installer-update.log`;
- временные файлы установщика `/tmp/selfhost-*`, `/tmp/addon.sh`.

Для установки из нашего ISO дополнительно восстанавливаются изменения хоста,
которые делал firstboot-хук:

- удаляется `/etc/apt/sources.list.d/pve-no-subscription.sources`, созданный
  установщиком;
- `pve-enterprise.sources` и `ceph.sources` возвращаются к исходному виду
  (`Enabled: false` убирается; если firstboot сохранил точные копии в
  `/var/lib/samohosting_installer/backup/`, восстанавливаются они);
- `/etc/default/console-setup` возвращается к исходным значениям (из бэкапа, а
  для старых установок — стандартные `CODESET="Lat15"`, `FONTFACE="Fixed"`,
  `FONTSIZE="16"`), вызывается `setupcon --force`.

Если Wizard ставился на обычный PVE через `start-install.sh` (без нашего ISO),
apt-репозитории и `console-setup` не трогались — команда их не меняет.

## 4. Что сохраняется

- все LXC-контейнеры и VM Proxmox, их диски, `containers.json` им больше не нужен;
- все рабочие сервисы и данные приложений внутри контейнеров/VM;
- `selfhost-smb-mount.service`, `/usr/local/sbin/selfhost-smb-mount.sh`,
  `/var/log/selfhost-smb-mount.log` и `/etc/samohosting_installer/smb-share.credentials`
  (нужен для работы SMB-монтирования на хосте);
- `/mnt/credentials/credentials.txt` (его читает nextExplorer через bind-монт) и
  общая папка `/mnt/smb_share`.

То есть после удаления остаётся чистый Proxmox VE с работающими контейнерами,
VM и сервисами, но без Wizard и следов установщика на хосте.

## 5. Проверка

Проверено 20.12.2026 на тестовой VM 900 (установка из нашего ISO):

- после `remove-samohosting --yes` все контейнеры (CT200–CT209, включая
  nextExplorer и ONLYOFFICE) остались запущены; HTTP-проверки nextExplorer,
  ONLYOFFICE и Dashy отвечают `200`;
- `selfhost-smb-mount.service` остался активен, `/mnt/smb_share` смонтирован
  через CIFS, `/mnt/credentials/credentials.txt` и
  `/etc/samohosting_installer/smb-share.credentials` на месте;
- удалены `/opt/samohosting_installer`, `/var/lib/samohosting_installer`,
  `selfhost-wizard-tui.service`, `start-samohosting`, `remove-samohosting`,
  маркеры/отчёты/логи/временные файлы; в `/etc/samohosting_installer` остался
  только `smb-share.credentials`;
- восстановлены `pve-enterprise.sources` и `ceph.sources`, удалён
  `pve-no-subscription.sources`, возвращены стандартные значения
  `console-setup`;
- отдельно проверена установка Wizard на обычный PVE через `start-install.sh`:
  команда `remove-samohosting` ставится вместе с `start-samohosting`, знает,
  что apt/консоль не менялись, и после удаления снова оставляет хост чистым.

Вернуть Wizard после удаления: `start-install.sh` (см. выше).
