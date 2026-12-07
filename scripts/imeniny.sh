#!/usr/bin/env bash
#
# imeniny.sh — именины сегодня (православные имена дня):
#
#   🎂 25 ноября, среда · Именины
#      Александр, Арсакий, Афанасий, … , Феодор
#
# Данные: ru.wikipedia.org, страница-дата («25 ноября») → секция «Именины».
#
# Использование:
#   ./imeniny.sh [ГГГГ-ММ-ДД]   # без аргумента — сегодня (дата нужна для проверки)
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
DPAGE="/tmp/opencode/imeniny_date_page.wiki"

# заголовок дата-страницы («25 ноября»)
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

path = sys.argv[1]
wt = open(path, encoding='utf-8').read()

gen = ['января','февраля','марта','апреля','мая','июня',
       'июля','августа','сентября','октября','ноября','декабря']
week = ['понедельник','вторник','среда','четверг','пятница','суббота','воскресенье']

def clean(t):
    t = re.sub(r'\[\[[^|\]]*\|([^\]]*)\]\]', r'\1', t)   # [[А|Б]] → Б
    t = re.sub(r'\[\[([^\]]*)\]\]', r'\1', t)             # [[Б]] → Б
    t = t.replace("'''", '').replace("''", '')            # жирный/курсив
    t = re.sub(r'{{[^}]*}}', '', t)                       # шаблоны/сноски
    t = re.sub(r'<ref[^>]*>.*?</ref>', '', t, flags=re.S) # inline-сноски
    t = re.sub(r'<ref[^/]*/>', '', t)
    t = re.sub(r'<br\s*/?>', ' ', t)
    t = re.sub(r'<[a-z][a-z0-9]*[^>]*>', '', t)           # остатки тегов (<small>)
    t = re.sub(r'</[a-z][a-z0-9]*>', '', t)                # и закрывающих (</small>)
    t = re.sub(r',\s*,', ',', t)                          # «Марк, , Михаил» → «Марк, Михаил»
    t = re.sub(r'\s+', ' ', t).strip(' |,')
    return t.rstrip('.')

today = datetime.date.today()
if len(sys.argv) > 2 and sys.argv[2]:
    today = datetime.date.fromisoformat(sys.argv[2])

m = re.search(r'^==+\s*Именины\s*==+\s*\n(.*?)(?=^==+\s*|\Z)', wt, re.M | re.S)
if not m:
    print('🎂 Именины на %d %s не найдены' % (today.day, gen[today.month-1])); sys.exit(0)

bullets = []
for l in m.group(1).split('\n'):
    ls = l.lstrip()
    if ls.startswith('*'):
        b = clean(ls[1:])
        # только православные именины — католические не выводим
        if not b or b.lower().startswith('католические'):
            continue
        b = re.sub(r'^[А-Яа-яЁё]+:\s*', '', b)   # «Православные: » → ничего
        bullets.append(b)

if not bullets:
    print('🎂 Именины на %d %s не найдены' % (today.day, gen[today.month-1])); sys.exit(0)

print('🎂 %d %s, %s · Именины' % (today.day, gen[today.month-1], week[today.weekday()]))
for b in bullets:
    print('   ' + b[0].upper() + b[1:])
PY