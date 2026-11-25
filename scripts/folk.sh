#!/usr/bin/env bash
#
# folk.sh — народный календарь с приметами (короткая строка на сегодня):
#
#   🗓️ 25 ноября, среда · День подарков, Иван Милостивый
#      Коли на Ивана — снега, зима до Введенья (4 декабря) с места
#      не сдвинется. Если на Ивана — дождь, то до Введенья будет тож.
#      Перед Филипповским постом поминали предков. В Белорусском Полесье
#      старались с кем-нибудь хоть чем-нибудь поделиться, подарить что-либо.
#
# Данные: ru.wikipedia.org, статья «Русский месяцеслов» (весь год одним
# файлом; дни указаны по старому стилю). Текущая дата переводится в старый
# стиль (−13 дней, XX–XXI века).
#
# Использование:
#   ./folk.sh [ГГГГ-ММ-ДД]   # без аргумента — сегодня (дата нужна для проверки)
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
TMP="/tmp/opencode/folk_mesyaceslov.wiki"
DPAGE="/tmp/opencode/folk_date_page.wiki"

curl -s -G --proxy "$PROXY" --max-time 40 -A "$UA" \
  --data-urlencode "title=Русский месяцеслов" --data-urlencode "action=raw" \
  -o "$TMP" "https://ru.wikipedia.org/w/index.php"

# дата-страница («25 ноября») — там секция «Приметы» с полным смыслом
DDAY=$((10#$(date -d "${1:-today}" +%d)))
case "$(date -d "${1:-today}" +%m)" in
  01) MGEN=января;;  02) MGEN=февраля;; 03) MGEN=марта;;   04) MGEN=апреля;;
  05) MGEN=мая;;     06) MGEN=июня;;    07) MGEN=июля;;    08) MGEN=августа;;
  09) MGEN=сентября;; 10) MGEN=октября;; 11) MGEN=ноября;;  12) MGEN=декабря;;
esac
curl -s -G --proxy "$PROXY" --max-time 30 -A "$UA" \
  --data-urlencode "title=${DDAY} ${MGEN}" --data-urlencode "action=raw" \
  -o "$DPAGE" "https://ru.wikipedia.org/w/index.php"

python3 - "$TMP" "$DPAGE" "${1:-}" <<'PY'
import re, sys, datetime

path, dpage = sys.argv[1], sys.argv[2]
wt = open(path, encoding='utf-8').read()

months = ['Январь','Февраль','Март','Апрель','Май','Июнь',
          'Июль','Август','Сентябрь','Октябрь','Ноябрь','Декабрь']
nxt = {months[i]: (months[i+1] if i+1 < 12 else 'Подвижные даты') for i in range(12)}
gen = {'Январь':'января','Февраль':'февраля','Март':'марта','Апрель':'апреля',
       'Май':'мая','Июнь':'июня','Июль':'июля','Август':'августа',
       'Сентябрь':'сентября','Октябрь':'октября','Ноябрь':'ноября','Декабрь':'декабря'}
week = ['понедельник','вторник','среда','четверг','пятница','суббота','воскресенье']

def clean(t):
    t = re.sub(r'\[\[[^|\]]*\|([^\]]*)\]\]', r'\1', t)   # [[А|Б]] → Б
    t = re.sub(r'\[\[([^\]]*)\]\]', r'\1', t)             # [[Б]] → Б
    t = t.replace("'''", '').replace("''", '')            # жирный/курсив
    t = re.sub(r'{{[^}]*}}', '', t)                       # шаблоны/сноски
    t = re.sub(r'<ref[^>]*>.*?</ref>', '', t, flags=re.S) # inline-сноски
    t = re.sub(r'<ref[^/]*/>', '', t)
    t = re.sub(r'<br\s*/?>', ' ', t)
    return re.sub(r'\s+', ' ', t).strip(' |')

# дата: новый стиль → старый (−13 дней)
today = datetime.date.today()
if len(sys.argv) > 3 and sys.argv[3]:
    today = datetime.date.fromisoformat(sys.argv[3])
old = today - datetime.timedelta(days=13)
mon = months[old.month - 1]

m = re.search(r'^==+\s*%s\s*==+\s*\n(.*?)(?=^==+\s*%s\s*==+)' % (mon, nxt[mon]), wt, re.M | re.S)
if not m:
    print('🗓️ Народный календарь: раздел «%s» не найден' % mon); sys.exit(1)
body = m.group(1)

res = None
for cell in re.split(r'\n\|\s*-\s*\n', body):
    rows = [l for l in cell.split('\n') if l.lstrip().startswith('|')]
    if len(rows) < 2:
        continue
    dm = re.search(r'(\d{1,2})[\s\u00a0]*([а-яё]+)', rows[0].lstrip('| ').replace('<br>', ' '))
    if not dm or int(dm.group(1)) != old.day:
        continue
    parts = re.split(r'<br\s*/?>', rows[1].lstrip('| '), maxsplit=1)
    res = (clean(parts[0]), clean(parts[1]) if len(parts) > 1 else '')
    break

if not res:
    print('🗓️ Народный календарь: день не найден'); sys.exit(1)

name, text = res
sents = re.split(r'(?<=[.!?…])\s+', text) if text else []
first = sents[0] if sents else ''
rest = ' '.join(sents[1:]).strip()

# строка 2 — примета. Берём полные приметы с дата-страницы Википедии
# («25 ноября» → секция «Приметы») — там смысл раскрыт («коли снега,
# зима до Введенья с места не сдвинется»), а не обрублен первой фразой.
# Если секции/буллетов нет — запасной вариант: первое предложение месяцеслова.
omen = first
try:
    page = open(dpage, encoding='utf-8').read()
    sec = re.search(r'^==+\s*Приметы\s*==+\s*\n(.*?)(?=^==+\s*|\Z)', page, re.M | re.S)
    if sec:
        bullets = []
        for l in sec.group(1).split('\n'):
            ls = l.lstrip()
            if ls.startswith('*'):
                b = clean(ls[1:].strip())
                if b:
                    bullets.append(b)
        if bullets:
            omen = ' '.join(bullets)
except OSError:
    pass
if len(omen) > 600:                                  # страховка от очень длинных
    cut = omen[:600].rfind(' ')
    omen = omen[:cut] + '…' if cut > 0 else omen[:600] + '…'

print('🗓️ %d %s, %s · %s' % (today.day, gen[months[today.month-1]],
                             week[today.weekday()], name))
if omen:
    print('   ' + omen[0].upper() + omen[1:])
if rest:
    print('   ' + rest[0].upper() + rest[1:])
PY