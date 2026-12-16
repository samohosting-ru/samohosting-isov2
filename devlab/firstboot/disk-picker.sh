#!/bin/bash
# Обёртка над proxmox-fetch-answer для установочного образа.
#
# Перед началом автоустановки показывает предупреждение о полном стирании
# выбранного диска. Если в answer-файле включён авто-выбор диска
# (filter.DEVNAME + маркер # selfhost-disk-auto), перечисляет подходящие
# внутренние диски, даёт выбрать нужный и только после нажатия «Продолжить»
# подставляет disk-list = ["<выбранный диск>"].
#
# Вывод интерфейса идёт на /dev/tty1 (не в stdout!): stdout — это answer-файл,
# который unconfigured.sh перенаправляет в /run/automatic-installer-answers.
# Сеть по DHCP проверяется здесь же (после dhclient из unconfigured.sh):
# при наличии IPv4 адрес показывается на экране диска, без IPv4 установка
# останавливается с предупреждением, чтобы не получить хост с 0.0.0.0.

set -u

REAL="${SELFHOST_FETCH_ANSWER_REAL:-/usr/bin/proxmox-fetch-answer.real}"
SYS_BLOCK="${SELFHOST_SYS_BLOCK:-/sys/block}"
TTY_DEV="${SELFHOST_PICKER_TTY:-/dev/tty1}"
# Минимальный размер системного диска для рекомендуемого набора: сумма
# resources.disk_gb его приложений + запас под PVE (root/swap/метаданные LVM).
# Значение подставляется при сборке ISO (devlab/wizard_dist.py); 104 — fallback.
RECOMMENDED_DISK_GB="${SELFHOST_RECOMMENDED_DISK_GB:-@RECOMMENDED_DISK_GB@}"
case "$RECOMMENDED_DISK_GB" in
  ''|*[!0-9]*) RECOMMENDED_DISK_GB=104;;
esac
[ -w "$TTY_DEV" ] || TTY_DEV=/dev/console

# Служебные вызовы (vlan-id и т.п.) пропускаем без интерфейса.
if [ "$#" -gt 0 ]; then
  exec "$REAL" "$@"
fi

RAW="$(mktemp /tmp/selfhost-answer.XXXXXX)" || exit 1
LIST_TMP=""
SORT_TMP=""
TTY_BACKUP=""
FD_OPEN=0

cleanup() {
  rm -f "$RAW" ${LIST_TMP:+"$LIST_TMP"} ${SORT_TMP:+"$SORT_TMP"}
  if [ "$FD_OPEN" = "1" ]; then
    exec 9>&- 2>/dev/null || true
  fi
  if [ -n "$TTY_BACKUP" ]; then
    stty "$TTY_BACKUP" <"$TTY_DEV" 2>/dev/null || true
  fi
  printf '\033[?25h' >"$TTY_DEV" 2>/dev/null || true
}
trap cleanup EXIT

if ! "$REAL" >"$RAW"; then
  exit 1
fi

AUTO=0
if grep -Fxq '# selfhost-disk-auto' "$RAW" 2>/dev/null || \
   grep -q '^filter\.DEVNAME = ' "$RAW" 2>/dev/null; then
  AUTO=1
fi

EXPLICIT=""
if [ "$AUTO" = "0" ]; then
  EXPLICIT="$(sed -n 's/^disk-list = \["\([^"]*\)"\]$/\1/p' "$RAW" | head -n 1)"
  if [ -z "$EXPLICIT" ]; then
    # Нестандартный answer — не вмешиваемся.
    cat "$RAW"
    exit 0
  fi
fi

disk_meta() { # имя → DISK_HUMAN, DISK_KIND, DISK_MODEL, DISK_GB
  local name="$1" dir="$SYS_BLOCK/$1" size model rot rem real
  DISK_HUMAN="?"
  DISK_KIND="диск"
  DISK_MODEL="неизвестно"
  DISK_GB=0
  [ -d "$dir" ] || return 0
  rem="$(cat "$dir/removable" 2>/dev/null || echo 0)"
  [ "$rem" = "1" ] && return 0
  real="$(readlink -f "$dir" 2>/dev/null || echo "$dir")"
  case "$real" in *"/usb"*) return 0;; esac
  size="$(cat "$dir/size" 2>/dev/null || echo 0)"
  case "$size" in ''|*[!0-9]*) return 0;; esac
  [ "$size" -gt 0 ] || return 0
  rot="$(cat "$dir/queue/rotational" 2>/dev/null || echo 1)"
  model=""
  for mf in "$dir/device/model" "$dir/device/name" "$dir/device/vendor"; do
    if [ -r "$mf" ]; then
      model="$(head -c 64 "$mf" 2>/dev/null | tr -d '\000\r\n' | tr '\t' ' ' | sed 's/^ *//;s/ *$//')"
      [ -n "$model" ] && break
    fi
  done
  [ -n "$model" ] || model="диск"
  DISK_MODEL="$model"
  DISK_GB="$(awk -v s="$size" 'BEGIN { printf "%d", s * 512 / 1073741824 }')"
  DISK_HUMAN="$(awk -v s="$size" 'BEGIN {
    b = s * 512;
    if (b >= 1099511627776) printf "%.1f TB", b / 1099511627776;
    else if (b >= 1073741824) printf "%.0f GB", b / 1073741824;
    else if (b >= 1048576) printf "%.0f MB", b / 1048576;
    else printf "%.0f KB", b / 1024;
  }')"
  case "$name" in
    nvme*) DISK_KIND="NVMe SSD";;
    sd*)
      if [ "$rot" = "0" ]; then DISK_KIND="SATA SSD"; else DISK_KIND="SATA HDD"; fi;;
    vd*|xvd*) DISK_KIND="virtio";;
    *) DISK_KIND="диск";;
  esac
}

NAMES=()
HUMANS=()
KINDS=()
MODELS=()
SIZES_GB=()

if [ "$AUTO" = "1" ]; then
  SORTED=()
  for d in "$SYS_BLOCK"/*; do
    [ -d "$d" ] || continue
    name="${d##*/}"
    case "$name" in
      loop*|ram*|zram*|sr*|fd*|dm-*|md-*|nbd*) continue;;
    esac
    disk_meta "$name"
    [ "$DISK_HUMAN" = "?" ] && continue
    case "$name" in
      nvme*) cls=1;;
      sd*) if [ "$DISK_KIND" = "SATA SSD" ]; then cls=0; else cls=2; fi;;
      vd*|xvd*) cls=3;;
      *) cls=4;;
    esac
    SORTED+=("$(printf '%s\t%s\t%s\t%s\t%s\t%s' "$cls" "$name" "$DISK_HUMAN" "$DISK_KIND" "$DISK_MODEL" "$DISK_GB")")
  done
  if [ "${#SORTED[@]}" -gt 0 ]; then
    # Без process substitution: в минимальном окружении установщика
    # может не быть /dev/fd.
    LIST_TMP="$(mktemp /tmp/selfhost-disks.XXXXXX)" || exit 1
    SORT_TMP="$(mktemp /tmp/selfhost-disks-sorted.XXXXXX)" || exit 1
    printf '%s\n' "${SORTED[@]}" >"$LIST_TMP"
    sort -t$'\t' -k1,1n -k2,2 "$LIST_TMP" >"$SORT_TMP"
    while IFS=$'\t' read -r _cls name hsize kind model gb; do
      [ -n "$name" ] || continue
      NAMES+=("$name")
      HUMANS+=("$hsize")
      KINDS+=("$kind")
      MODELS+=("$model")
      SIZES_GB+=("${gb:-0}")
    done <"$SORT_TMP"
    rm -f "$LIST_TMP" "$SORT_TMP"
    LIST_TMP=""
    SORT_TMP=""
  fi
else
  disk_meta "$EXPLICIT"
  NAMES+=("$EXPLICIT")
  HUMANS+=("$DISK_HUMAN")
  KINDS+=("$DISK_KIND")
  MODELS+=("$DISK_MODEL")
  SIZES_GB+=("$DISK_GB")
fi

setup_tty() {
  TTY_BACKUP="$(stty -g <"$TTY_DEV" 2>/dev/null || true)"
  stty -echo -icanon min 1 time 0 <"$TTY_DEV" 2>/dev/null || true
  printf '\033[?25l' >"$TTY_DEV" 2>/dev/null || true
  # Кириллический шрифт для консоли установщика (best-effort).
  setfont /usr/share/consolefonts/CyrSlav-Terminus32x16.psf.gz \
    >/dev/null 2>&1 || true
}

setup_tty

# Проверка сети выполняется после dhclient из unconfigured.sh и до старта
# автоустановщика. Без IPv4 установка дала бы хост с 0.0.0.0 и нерабочий
# firstboot — поэтому останавливаемся сразу на экране выбора диска.
detect_ipv4() {
  local out="" addr
  if [ "${SELFHOST_PICKER_IPV4+x}" = "x" ]; then
    printf '%s\n' "$SELFHOST_PICKER_IPV4"
    return 0
  fi
  if command -v ip >/dev/null 2>&1; then
    out="$(ip -4 -o addr show scope global 2>/dev/null | awk '
      { for (i = 1; i <= NF; i++) if ($i == "inet") {
          split($(i + 1), a, "/"); print a[1] } }')"
  fi
  if [ -z "$out" ] && command -v hostname >/dev/null 2>&1; then
    out="$(hostname -I 2>/dev/null | tr ' ' '\n')"
  fi
  for addr in $out; do
    case "$addr" in
      ""|0.0.0.0|127.*|169.254.*) continue ;;
      *.*.*.*) printf '%s\n' "$addr"; return 0 ;;
    esac
  done
  return 0
}

if [ "${#NAMES[@]}" -eq 0 ]; then
  {
    printf '\033[2J\033[H'
    printf '\033[1;33mProxmox Samohosting Edition v2\033[0m\n\n'
    printf 'Уважаемый пользователь, не найден подходящий диск для установки.\n'
    printf 'Проверьте подключение диска и перезагрузитесь.\n\n'
    printf 'Нажмите Enter для выхода.\n'
  } >"$TTY_DEV"
  IFS= read -rsn1 <"$TTY_DEV" || true
  exit 1
fi

NET_IPV4="$(detect_ipv4)"
if [ -z "$NET_IPV4" ]; then
  {
    printf '\033[2J\033[H'
    printf '\033[1;33mProxmox Samohosting Edition v2\033[0m\n\n'
    printf '\033[1;31mВНИМАНИЕ: сеть по DHCP не получена (нет IPv4-адреса)!\033[0m\n\n'
    printf 'Установка остановлена, чтобы не получить систему с адресом 0.0.0.0.\n\n'
    printf 'Проверьте сетевой кабель, роутер и DHCP-сервер,\n'
    printf 'затем перезагрузите компьютер и повторите установку.\n'
  } >"$TTY_DEV"
  IFS= read -rsn1 <"$TTY_DEV" || true
  sleep 86400
  exit 1
fi

COUNT="${#NAMES[@]}"
if [ "$AUTO" = "1" ] && [ "$COUNT" -gt 1 ]; then
  SEL=0
  FOCUS=0
else
  SEL=0
  FOCUS="$COUNT"   # сразу на кнопке «Продолжить»
fi

draw() {
  local i mark line selname="${NAMES[$SEL]}"
  {
    printf '\033[2J\033[H'
    printf '\033[1;33mProxmox Samohosting Edition v2\033[0m\n\n'
    printf '\033[1;32mСеть (DHCP): %s\033[0m\n\n' "$NET_IPV4"
    printf 'Уважаемый пользователь, сейчас будет произведена установка\n'
    printf 'Proxmox Samohosting Edition v2:\n'
    printf '  - полностью в автоматическом режиме;\n'
    printf '  - \033[1;33mВАЖНО!\033[0m будет полностью стерт диск:\n'
    printf '    /dev/%s (%s, %s, %s)\n' \
      "$selname" "${HUMANS[$SEL]}" "${KINDS[$SEL]}" "${MODELS[$SEL]}"
    if [ "${SIZES_GB[$SEL]:-0}" -lt "$RECOMMENDED_DISK_GB" ]; then
      printf '\n\033[1;31mВажно! выбранный диск менее размера достаточного для\n'
      printf 'рекомендуемого набора (%s GB из %s GB)! Будет доступна только\n' \
        "${SIZES_GB[$SEL]:-0}" "$RECOMMENDED_DISK_GB"
      printf 'ручная установка выбранных приложений.\033[0m\n'
    fi
    printf '\n'
    if [ "${#NAMES[@]}" -gt 1 ]; then
      printf 'Выберите диск для установки (стрелки вверх/вниз):\n'
      for ((i = 0; i < ${#NAMES[@]}; i++)); do
        if [ "$i" -eq "$SEL" ]; then mark='(*)'; else mark='( )'; fi
        line="$(printf '  %s /dev/%s — %s, %s, %s' \
          "$mark" "${NAMES[$i]}" "${HUMANS[$i]}" "${KINDS[$i]}" "${MODELS[$i]}")"
        line="${line:0:78}"
        if [ "$i" -eq "$FOCUS" ]; then
          printf '\033[1;33m%s\033[0m\n' "$line"
        else
          printf '%s\n' "$line"
        fi
      done
      printf '\n'
    fi
    if [ "$FOCUS" -eq "${#NAMES[@]}" ]; then
      printf '\033[1;33m        [ Продолжить ]\033[0m\n'
      printf '\nEnter — начать установку, данные на диске будут стерты.\n'
    else
      printf '        [ Продолжить ]\n'
      printf '\nСтрелки — выбрать диск, Enter — зафиксировать выбор.\n'
    fi
  } >"$TTY_DEV"
}

exec 9<>"$TTY_DEV"
FD_OPEN=1

KEY=""
read_key() {
  local k seq
  KEY=""
  IFS= read -rsn1 -u 9 k || return 1
  case "$k" in
    $'\033')
      IFS= read -rsn1 -t 0.05 -u 9 seq || return 0
      if [ "$seq" = "[" ]; then
        IFS= read -rsn1 -t 0.05 -u 9 k || return 0
        case "$k" in
          A) KEY="up";;
          B) KEY="down";;
        esac
      fi
      ;;
    ''|$'\r'|$'\n') KEY="enter";;
    *) KEY="other";;
  esac
}

while :; do
  draw
  read_key || continue
  case "$KEY" in
    up)
      if [ "$FOCUS" -gt 0 ]; then
        FOCUS=$((FOCUS - 1))
        [ "$FOCUS" -lt "$COUNT" ] && SEL="$FOCUS"
      fi
      ;;
    down)
      if [ "$FOCUS" -lt "$COUNT" ]; then
        FOCUS=$((FOCUS + 1))
        [ "$FOCUS" -lt "$COUNT" ] && SEL="$FOCUS"
      fi
      ;;
    enter)
      if [ "$FOCUS" -lt "$COUNT" ]; then
        SEL="$FOCUS"
        FOCUS="$COUNT"
      else
        break
      fi
      ;;
  esac
done

CHOSEN="${NAMES[$SEL]}"

draw_notice() {
  {
    printf '\033[2J\033[H'
    printf '\033[1;33mProxmox Samohosting Edition v2\033[0m\n\n'
    printf 'Уважаемый пользователь!\n\n'
    printf 'Сейчас будет произведена первая часть установки ОС,\n'
    printf 'затем ПК будет выключен.\n\n'
    printf '\033[1;33mПосле выключения ПК:\033[0m\n'
    printf '  - удалите установочную флешку;\n'
    printf '  - включите ПК для продолжения установки.\n\n'
    printf '\033[1;36mПодсказка: если после включения - не происходит продолжение\n'
    printf 'установки - проверьте в настройках BIOS, что загрузка выбрана\n'
    printf 'с диска, который Вы выбрали на предыдущем экране.\033[0m\n\n'
    printf '\033[1;33m        [ Понял, начинаем установку! ]\033[0m\n'
  } >"$TTY_DEV"
}

while :; do
  draw_notice
  read_key || continue
  [ "$KEY" = "enter" ] && break
done

# Восстанавливаем консоль и убираем экран перед выводом автоустановщика.
printf '\033[2J\033[H\033[?25h' >"$TTY_DEV"
stty "$TTY_BACKUP" <"$TTY_DEV" 2>/dev/null || true
TTY_BACKUP=""
exec 9>&-
FD_OPEN=0

if [ "$AUTO" = "1" ]; then
  awk -v disk="$CHOSEN" '
    /^# selfhost-disk-auto$/ { next }
    /^filter\.DEVNAME = / { printf "disk-list = [\"%s\"]\n", disk; next }
    { print }
  ' "$RAW"
else
  cat "$RAW"
fi
