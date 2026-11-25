#!/usr/bin/env bash
#
# history.sh — этот день в истории, секция «События» (по 2 события на век,
# «тяжёлые» события — расстрел/казнь/война/гибель — отфильтрованы):
#
#   📜 25 ноября, среда · Этот день в истории
#      До XIX века: 1120 — в проливе Ла-Манш у берегов Нормандии потерпел
#      крушение «Белый корабль», в котором погибло…; 1177 — битва при Монжизаре
#      XIX век: …
#
# Данные: ru.wikipedia.org, страница-дата («25 ноября») → «События».
#
# Использование:
#   ./history.sh [ГГГГ-ММ-ДД]   # без аргумента — сегодня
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
DPAGE="/tmp/opencode/history_date_page.wiki"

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
    t = re.sub(r'\{\{iw\|([^}|]*)\|([^}|]*)\|[^}]*\}\}', r'\2', t, flags=re.I)
    t = re.sub(r'{{[^}]*}}', '', t)
    t = re.sub(r'<ref[^>]*>.*?</ref>', '', t, flags=re.S)
    t = re.sub(r'<ref[^/]*/>', '', t)
    t = re.sub(r'\[\[[^|\]]*\|([^\]]*)\]\]', r'\1', t)
    t = re.sub(r'\[\[([^\]]*)\]\]', r'\1', t)
    t = re.sub(r'<[a-z][a-z0-9]*[^>]*>', '', t)
    t = re.sub(r'</[a-z][a-z0-9]*>', '', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t.rstrip(';.')

today = datetime.date.today()
if len(sys.argv) > 2 and sys.argv[2]:
    today = datetime.date.fromisoformat(sys.argv[2])

head = '%d %s, %s' % (today.day, gen[today.month-1], week[today.weekday()])

m = re.search(r'^==+\s*События\s*==+\s*\n(.*?)(?=^==+\s*(?:Родились|См\.\s*также)\s*==+|\Z)',
              wt, re.M | re.S)
if not m:
    print('📜 %s · Событий не найдено' % head); sys.exit(1)

parts = re.split(r'^===\s*(.*?)\s*===\s*$', m.group(1), flags=re.M)
out = []
for i in range(1, len(parts), 2):
    label = parts[i].strip()
    if not label:
        continue
    events = []
    for line in parts[i+1].split('\n'):
        ls = line.strip()
        if not ls.startswith('*') or ls.startswith('**'):   # ** — подпункты, пропускаем
            continue
        ev = clean(ls[1:].strip())
        if not ev:
            continue
        ev = re.sub(r'^(\d{1,4})\s*:\s*', r'\1 — ', ev)     # «1801: …» → «1801 — …»
        if '—' in ev:                                   # «год — описание»
            y, d = ev.split('—', 1)
            if not d.strip():                           # описание пустое — пропускаем
                continue
            ev = '%s — %s' % (y.strip(), d.strip())
        # «тяжёлые» события не выводим (расстрел/казнь/война/гибель и т.п.) —
        # сообщение для семейного чата, мрачное ни к чему
        HEAVY = ('расстрел', 'казн', 'убийств', 'войн', 'террор', 'геноцид', 'погиб',
                 'восстан', 'смерт', 'голод', 'эпидеми', 'холокост', 'взрыв',
                 'землетряс', 'катастроф', 'крушени')
        if any(w in ev.lower() for w in HEAVY):
            continue
        if len(ev) > 120:
            cut = ev[:120].rfind(' ')
            ev = ev[:cut] + '…' if cut > 0 else ev[:120] + '…'
        events.append(ev)
    if events:
        out.append((label, events[:2]))

if not out:
    print('📜 %s · Событий не найдено' % head); sys.exit(1)

print('📜 %s · Этот день в истории' % head)
for label, events in out:
    print('   %s: %s' % (label, '; '.join(events)))
PY