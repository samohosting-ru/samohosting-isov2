#!/usr/bin/env bash
# Автотест консольного wizard: гоняет TUI по клавишам и проверяет состояние.
# Состояние TUI пишет в /run/selfhost-tui.state (screen, selected, query, fit_level…).
#
#   bash devlab/ui-test.sh
set -uo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/config.sh"

PASS=0; FAIL=0
ok()   { printf '  [ OK ] %s\n' "$*"; PASS=$((PASS+1)); }
bad()  { printf '  [FAIL] %s\n' "$*"; FAIL=$((FAIL+1)); }

SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)
ssh_lab() { ssh "${SSH_OPTS[@]}" "root@$LAB_IP" "$@"; }
press()   { qm sendkey "$VMID" "$@"; sleep 0.35; }

state_get() {
  ssh_lab "python3 - <<'PY'
import json
try:
    d = json.load(open('/run/selfhost-tui.state'))
except Exception:
    print('')
else:
    print(d.get('$1', ''))
PY"
}

wait_state() { # field expected timeout_s
  local field="$1" expected="$2" timeout="${3:-15}" i
  for ((i = 0; i < timeout * 4; i++)); do
    [[ "$(state_get "$field")" == "$expected" ]] && return 0
    sleep 0.25
  done
  return 1
}

check_state() { # field expected label
  local actual
  actual="$(state_get "$1")"
  if [[ "$actual" == "$2" ]]; then
    ok "$3 ($1=$actual)"
  else
    bad "$3 (ожидали $1=$2, получили '$actual')"
  fi
}

ensure_lab_ip || { echo "не нашёл лабораторную VM ($LAB_FQDN, MAC $LAB_MAC)" >&2; exit 1; }

echo "== подготовка =="
ssh_lab 'systemctl restart selfhost-wizard-tui' >/dev/null
if ! wait_state screen main 20; then
  bad "TUI не поднялся"
  echo "== итог: $PASS ok, $FAIL fail =="
  exit 1
fi
ok "TUI на главном экране"
for _ in $(seq 1 80); do
  ns="$(state_get net_state)"
  [[ "$ns" == "online" || "$ns" == "partial" ]] && break
  sleep 0.25
done
if [[ "$(state_get net_state)" == "online" || "$(state_get net_state)" == "partial" ]]; then
  ok "проверка сети завершена ($(state_get net_state))"
else
  bad "проверка сети не завершилась ($(state_get net_state))"
fi

echo "== меню =="
check_state screen main "главное меню"
check_state menu_sel 0 "по умолчанию выбран первый пункт"
check_state disk_blocked False "системный диск проходит порог автоустановки"
if [[ "$(state_get menu)" == *"Домашняя лаборатория by samohosting.ru"* ]]; then
  ok "пункт «Домашняя лаборатория by samohosting.ru» есть"
else
  bad "нет фирменного пункта в меню"
fi

if [[ "$(state_get menu)" == *"Другие готовые типовые конфигурации"* ]]; then
  bad "пункт «Другие готовые типовые конфигурации» всё ещё в меню"
else
  ok "пункта «Другие готовые типовые конфигурации» нет"
fi

echo "== фирменный пресет: чекбоксы и частичный выбор =="
press ret
wait_state screen preset_detail 10 || bad "пресет не открылся"
check_state screen preset_detail "открылся состав пресета"
initial_count="$(state_get selected_count)"
if [[ "$initial_count" =~ ^[1-9][0-9]*$ ]]; then
  ok "по умолчанию отмечены приложения пресета ($initial_count)"
else
  bad "состав пресета пуст"
fi
press ret
sleep 0.5
after_count="$(state_get selected_count)"
if [[ "$after_count" -eq $((initial_count - 1)) ]]; then
  ok "Enter снял одно приложение ($initial_count → $after_count)"
else
  bad "Enter не снял приложение ($initial_count → $after_count)"
fi
press tab
wait_state screen selected 10 || bad "Tab не открыл «Выбранное»"
check_state screen selected "Tab открывает обзор"
check_state selected_focus install "в «Выбранном» выбрана кнопка «Установить»"
press esc; sleep 0.3
press esc; sleep 0.3
press esc; sleep 0.3
wait_state screen main 10 || bad "не вернулись в меню"

echo "== ручной выбор: категории, выбор, поиск =="
press down; press ret
wait_state screen categories 10 || bad "каталог не открылся"
check_state screen categories "открылись категории"
check_state selected_count 0 "при входе в ручной выбор предвыбор пуст"

press ret
wait_state screen apps 10 || bad "категория не открылась"
press ret
sleep 0.5
check_state selected_count 1 "Enter выбрал приложение"
press tab
wait_state screen selected 10 || bad "обзор не открылся"
check_state selected_focus install "кнопка «Установить» выбрана (ручной выбор)"
press esc; sleep 0.3
press esc; sleep 0.3   # из apps в categories
press tab
wait_state screen selected 10 || bad "Tab из категорий не открыл выбранное"
check_state selected_focus install "Tab с экрана категорий ведёт к установке"
press esc
wait_state screen categories 5 || bad "Esc из выбранного не вернул на категории"
check_state screen categories "возврат из выбранного на категории"

echo "== сквозной поиск =="
for key in j e l l y; do press "$key"; done
wait_state screen search 10 || bad "поиск не открылся"
check_state query jelly "запрос введён"
press ret
sleep 0.5
if [[ "$(state_get selected)" == *"jellyfin"* ]]; then
  ok "Enter выбрал Jellyfin из поиска"
else
  bad "Jellyfin не попал в выбор"
fi
press esc; sleep 0.3

echo "== fit-статус =="
fit_level="$(state_get fit_level)"
if [[ -n "$fit_level" ]]; then ok "fit-статус считается ($fit_level)"; else bad "fit-статус пуст"; fi

echo "== автозапуск =="
ssh_lab 'systemctl restart selfhost-wizard-tui' >/dev/null
wait_state screen main 20 || bad "TUI не поднялся для автозапуска"
if wait_state screen install 20; then
  ok "через 10 с бездействия открылся экран установки"
else
  bad "автозапуск не сработал"
fi
check_state fit_level fail "fit показывает превышение (красный)"

echo "== итог: $PASS ok, $FAIL fail =="
[[ $FAIL -eq 0 ]]
