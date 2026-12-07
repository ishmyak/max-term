#!/usr/bin/env bash
#
# prazdnik.sh — праздники дня, подсекции «Международные» (все), «Национальные»
# (только Россия) и «Народные» секции «Праздники и памятные дни»:
#
#   🎊 7 июля, вторник · Праздники дня
#      Международные:
#      — Всемирный день поцелуя
#      Россия:
#      — День военного миротворца
#      Народные:
#      — Россия, Белоруссия, Украина — Иван Купала
#
# Данные: ru.wikipedia.org, страница-дата («7 июля»).
#
# Использование:
#   ./prazdnik.sh [ГГГГ-ММ-ДД]   # без аргумента — сегодня
#
# Требуется: curl, python3, ~/.proxy_credentials

set -euo pipefail

PROXY=""
if [[ -f "$HOME/.proxy_credentials" ]]; then
  # shellcheck disable=SC1090
  source "$HOME/.proxy_credentials"
  PROXY="http://${PROXY_USER}:${PROXY_PASS}@${PROXY_HOST}:${PROXY_PORT}"
elif [[ -n "${https_proxy:-}" ]]; then
  PROXY="$https_proxy"
else
  echo "Ошибка: не найден ~/.proxy_credentials и не задан https_proxy" >&2
  exit 2
fi
command -v python3 >/dev/null || { echo "Ошибка: нужен python3" >&2; exit 2; }

UA="Mozilla/5.0 (X11; Linux x86_64; rv:109.0) Gecko/20100101 Firefox/115.0"
DPAGE="/tmp/opencode/prazdnik_date_page.wiki"

DDAY=$((10#$(date -d "${1:-today}" +%d)))
case "$(date -d "${1:-today}" +%m)" in
  01) MGEN=января;;  02) MGEN=февраля;; 03) MGEN=марта;;   04) MGEN=апреля;;
  05) MGEN=мая;;     06) MGEN=июня;;    07) MGEN=июля;;    08) MGEN=августа;;
  09) MGEN=сентября;; 10) MGEN=октября;; 11) MGEN=ноября;;  12) MGEN=декабря;;
esac

curl -s -G --proxy "$PROXY" --max-time 30 -A "$UA" \
  --data-urlencode "title=${DDAY} ${MGEN}" --data-urlencode "action=raw" \
  -o "$DPAGE" "https://ru.wikipedia.org/w/index.php"

python3 - "$DPAGE" "${1:-}" <<'PY'
import re, sys, datetime

wt = open(sys.argv[1], encoding='utf-8').read().lstrip('\ufeff')

gen = ['января','февраля','марта','апреля','мая','июня',
       'июля','августа','сентября','октября','ноября','декабря']
week = ['понедельник','вторник','среда','четверг','пятница','суббота','воскресенье']

def clean(t):
    t = re.sub(r'\{\{Флагификация\|([^}|]*)\|?[^}]*\}\}', r'\1', t, flags=re.I)  # {{Флагификация|Россия}} → Россия
    t = re.sub(r'\{\{iw\|([^}|]*)\|([^}|]*)\|[^}]*\}\}', r'\2', t, flags=re.I)
    t = re.sub(r'\{\{нп1\|([^}|]*)\|?[^}]*\}\}', r'\1', t, flags=re.I)  # {{нп1|Русское|...|...|English}} → Русское
    t = re.sub(r'\[\[Файл:[^\]]*\]\]', '', t)
    t = re.sub(r'{{[^}]*}}', '', t)
    t = re.sub(r'<ref[^>]*>.*?</ref>', '', t, flags=re.S)
    t = re.sub(r'<ref[^/]*/>', '', t)
    t = re.sub(r'\[\[[^|\]]*\|([^\]]*)\]\]', r'\1', t)
    t = re.sub(r'\[\[([^\]]*)\]\]', r'\1', t)
    t = re.sub(r'<[a-z][a-z0-9]*[^>]*>', '', t)
    t = re.sub(r'</[a-z][a-z0-9]*>', '', t)
    t = re.sub(r'\s*\(\d{3,4}\)\s*$', '', t)   # приписки года «(1992)»/«(2002)»
    t = re.sub(r'\s+', ' ', t).strip()
    return t.rstrip(';.')

today = datetime.date.today()
if len(sys.argv) > 2 and sys.argv[2]:
    today = datetime.date.fromisoformat(sys.argv[2])

head = '%d %s, %s' % (today.day, gen[today.month-1], week[today.weekday()])

m = re.search(r'^==+[^\n]*Праздники и памятные дни[^\n]*==+\s*\n(.*?)(?=^==[^=]|\Z)',
              wt, re.M | re.S)
body = m.group(1) if m else ''

def sub_section(sName):
    return re.search(r'^===\s*%s\s*===\s*\n(.*?)(?=^===[^=]|\Z)' % sName,
                     body, re.M | re.S)

def collect(section):
    items = []
    for line in section.group(1).split('\n'):
        ls = line.strip()
        if ls.startswith('*'):
            t = clean(ls[1:].strip())
            if t:
                items.append(t)
    return items

groups = []                      # (заголовок группы, записи)
sec = sub_section('Международные')
if sec:
    groups.append(('Международные', collect(sec)))
sec = sub_section('Национальные')
if sec:
    # Российские праздники: строки с упоминанием России
    items = []
    for line in sec.group(1).split('\n'):
        ls = line.strip()
        if ls.startswith('*') and 'Россия' in ls:
            t = clean(ls[1:].strip())
            t = re.sub(r'^[^—–-]+[—–-]\s*', '', t)  # префикс стран («Россия —», «Бел., Россия, … —»)
            if t:
                items.append(t)
    if items:
        groups.append(('Россия', items))
sec = sub_section('Народные')
if sec:
    groups.append(('Народные', collect(sec)))

groups = [(lbl, items) for lbl, items in groups if items]
if not groups:
    print('🎊 %s · Праздников нет' % head); sys.exit(0)

print('🎊 %s · Праздники дня' % head)
for lbl, items in groups:
    print('   %s:' % lbl)
    for t in items[:12]:
        print('   — ' + t[0].upper() + t[1:])
    if len(items) > 12:
        print('   — …')
PY