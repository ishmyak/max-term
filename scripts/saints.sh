#!/usr/bin/env bash
#
# saints.sh — святые дня (православные и католические), секция «Религиозные»:
#
#   ⛪ 25 ноября, среда · Святые дня
#      Православие
#      — Память пророка Ахии Силомлянина (960 год до н. э.)
#      — Память святителя Иоанна Милостивого, патриарха Александрийского
#
# Данные: ru.wikipedia.org, страница-дата («25 ноября») → «Религиозные».
#
# Использование:
#   ./saints.sh [ГГГГ-ММ-ДД]   # без аргумента — сегодня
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
DPAGE="/tmp/opencode/saints_date_page.wiki"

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

def clean(t, links=True):
    t = re.sub(r'\{\{iw\|([^}|]*)\|([^}|]*)\|[^}]*\}\}', r'\2', t, flags=re.I)  # {{iw|А|Б|..}} → Б
    t = re.sub(r'\[\[Файл:[^\]]*\]\]', '', t)              # иконки [[Файл:...]]
    t = t.replace("'''", '').replace("''", '')             # жирный/курсив
    t = re.sub(r'{{[^}]*}}', '', t)                        # шаблоны/сноски
    t = re.sub(r'<ref[^>]*>.*?</ref>', '', t, flags=re.S)  # inline-сноски
    t = re.sub(r'<ref[^/]*/>', '', t)
    if links:
        t = re.sub(r'\[\[[^|\]]*\|([^\]]*)\]\]', r'\1', t) # [[А|Б]] → Б
        t = re.sub(r'\[\[([^\]]*)\]\]', r'\1', t)           # [[Б]] → Б
    t = re.sub(r'<[a-z][a-z0-9]*[^>]*>', '', t)            # остатки тегов
    t = re.sub(r'</[a-z][a-z0-9]*>', '', t)
    t = re.sub(r'⟨[^⟩]*⟩', '', t)                          # артефакты «⟨…⟩»
    t = re.sub(r'\s+', ' ', t).strip().lstrip('* ')        # ведущая «* » от подсписков
    return t.rstrip(';.')

today = datetime.date.today()
if len(sys.argv) > 2 and sys.argv[2]:
    today = datetime.date.fromisoformat(sys.argv[2])

head = '%d %s, %s' % (today.day, gen[today.month-1], week[today.weekday()])

# секция «Религиозные» (заголовок может быть с иконкой: «=== [[Файл:…]] Религиозные ===»)
# стоп — на секции уровня 2–3 (включая «=== Именины ===»), но не на «==== … ====»
m = re.search(r'^==+[^\n]*Религиозные[^\n]*==+\s*\n(.*?)(?=^(?:==(?!=)|===(?!=))|\Z)',
              wt, re.M | re.S)
if not m:
    print('⛪ %s · Святые дня не найдены' % head); sys.exit(1)

body = re.split(r'\n===+\s*Именины\s*===+', m.group(1))[0]  # подстраховка от «Именины»

groups = []
cur = None
raw_entries = []                                   # на случай формата без групп
for line in body.split('\n'):
    ls = line.strip()
    if not ls:
        continue
    # группа: «; …», «'''…'''» или заголовок 4-го уровня «==== [[Файл:…]] Католицизм ====»
    if (ls.startswith(';') or ls.startswith("'''")
            or re.match(r'^={3,}\s*\[\[Файл:', ls)):
        if re.match(r'^={3,}\s*\[\[Файл:', ls):
            lbl = re.sub(r'^=+\s*', '', ls)
            lbl = re.sub(r'\s*=+\s*$', '', lbl)
            lbl = clean(lbl)
        else:
            lbl = clean(ls.lstrip('; ').strip("'"))
        if not lbl:
            continue
        cur = [lbl, []]
        groups.append(cur)
    elif ls.startswith(':') or ls.startswith('*'): # запись: «: — Память …;» или «* Праздник…»
        e = clean(ls[1:].lstrip('\u00a0— '))
        if e:
            if cur is not None:
                cur[1].append(e)
            else:
                raw_entries.append(e)

if not groups and raw_entries:
    groups = [['Святые дня', raw_entries]]

if not groups:
    print('⛪ %s · Святые дня не найдены' % head); sys.exit(1)

# православных записей нет совсем (списки иногда вынесены в отдельные
# статьи «Православный календарь: …») — честное сообщение, не ошибка
total_entries = sum(len(es) for lbl, es in groups if not lbl.lower().startswith('католи'))
if total_entries == 0:
    print('⛪ %s · Святые дня на странице не перечислены' % head); sys.exit(0)

print('⛪ %s · Святые дня' % head)
for lbl, entries in groups:
    if not entries or lbl.lower().startswith('католи'):   # только православие
        continue
    print('   ' + lbl)
    for e in entries[:12]:
        print('   — ' + e[0].upper() + e[1:])
    if len(entries) > 12:
        print('   — …')
PY