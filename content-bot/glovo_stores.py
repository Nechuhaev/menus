"""Заклади Glovo в наших містах: позначка «є в Glovo» в «Розсилці» і нові заклади в «Ресторани» -> «Нові заклади».
Кодом, без AI. Сторінки Glovo - через Firecrawl (FIRECRAWL_API_KEY).

1. Список закладів міста: сторінка «Їжа» і її фільтри за типом (бургери, піца, суші…) - кожна показує свою порцію
   закладів (параметр сторінки Glovo ігнорує). Назва - з картки («I love kebab / Я люблю кебаб» - обидва варіанти).
2. Зіставлення з нашими закладами міста за назвою (транслітом; мережа в Glovo - одна сторінка на місто, тож позначку
   отримують усі наші філії з цією назвою). Таблиця GlovoMatches -> «Розсилка»: мітка «Glovo ↗» і фільтр «Є в Glovo».
3. Яких у нас немає - кандидати в NewVenueCandidates (OsmKey «glovo:…», позначка «з Glovo», посилання на Glovo).
   Адреса, координати й години - спершу з OSM; не знайшлось - Firecrawl відкриває сторінку закладу в браузері
   й натискає «Інформація про заклад» (адреса й графік роботи по днях; ~5 кредитів на заклад).
   Далі - звична перевірка дублів (new_venues.duplicates).

Запуск:  python3 glovo_stores.py --dry-run          # зібрати й показати, нічого не писати (кредити на списки)
         python3 glovo_stores.py                    # записати (cron раз на місяць)
         python3 glovo_stores.py --city lviv        # одне місто
         python3 glovo_stores.py --no-browser       # без натискання «Інформація про заклад» (лише OSM)
"""
import argparse
import difflib
import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime

import requests

from new_venues import CANDIDATES_SQL, DUP_COLUMNS_SQL, FOOD_TYPES, address_of, duplicates, latin, osm_search
from sync_restaurants import get_db, get_localizable_value, osm_to_week

BASE = "https://glovoapp.com/uk/ua"
# наше місто -> міста Glovo (Київ у Glovo - два: правий і лівий берег)
CITIES = {
    "kyiv": ["kyiv-right-bank", "kyiv-left-bank"],
    "lviv": ["lviv"],
    "odesa": ["odesa"],
    "kharkiv": ["kharkiv"],
    "dnipro": ["dnipro"],
}
FOOD_PAGE = "categories/yizha_1"
# не заклади харчування: магазини, аптеки, службові «Glovo Express»
NOT_VENUE = re.compile(r"glovo|аптек|apteka|супермаркет|маркет\b|market\b|novus|сільпо|silpo|атб|ашан|auchan|metro\b|varus|"
                       r"фора\b|fora\b|eva\b|watsons|rozetka|epicentr|епіцентр|okko|окко|wog|socar|upg|квіти|flowers|зоо|zoo",
                       re.I)
CARD = re.compile(r"\[!\[([^\]]+)\]\([^)]*\)(?:(?!\]\(https://glovoapp\.com).)*?\]\((https://glovoapp\.com/uk/ua/[^/]+/stores/[^)\s?#]+)\)",
                  re.S)
PAUSE = 7  # секунд між запитами до Firecrawl (менше - 429 «забагато запитів»)
INFO_BUTTON = 'button[aria-label="Інформація про заклад"]'
DAYS = {"понеділок": "Mo", "вівторок": "Tu", "середа": "We", "четвер": "Th", "пʼятниця": "Fr", "п'ятниця": "Fr", "пятниця": "Fr",
        "субота": "Sa", "неділя": "Su"}


def firecrawl(url, actions=None, retries=3):
    key = os.environ.get("FIRECRAWL_API_KEY")
    if not key:
        raise SystemExit("FIRECRAWL_API_KEY немає в content-bot/.env")
    body = {"url": url, "formats": ["markdown"], "onlyMainContent": False, "proxy": "basic"}
    if actions:
        body["actions"] = actions
    for attempt in range(retries + 2):
        time.sleep(PAUSE)  # ліміт запитів Firecrawl на хвилину
        try:
            r = requests.post("https://api.firecrawl.dev/v2/scrape", timeout=180, headers={"Authorization": f"Bearer {key}"},
                              json=body)
            if r.status_code == 402:
                raise SystemExit("кредити Firecrawl закінчилися")
            if r.status_code == 200:
                return (r.json().get("data") or {}).get("markdown") or ""
            print(f"    ! {url}: {r.status_code}", flush=True)
            if r.status_code == 429:  # забагато запитів - чекаємо, скільки просить Firecrawl, чи хвилину
                try:
                    wait = int(r.headers.get("Retry-After") or 60)
                except ValueError:
                    wait = 60
                time.sleep(min(max(wait, 20), 120))
                continue
        except requests.RequestException as e:
            print(f"    ! {url}: {type(e).__name__}", flush=True)
        time.sleep(5 * (attempt + 1))
    return ""


def city_stores(glovo_city):
    """{посилання: [назви]} з «Їжі» й усіх її фільтрів за типом."""
    first = firecrawl(f"{BASE}/{glovo_city}/{FOOD_PAGE}")
    if not first:
        return {}
    types = sorted(set(re.findall(rf"{re.escape(BASE)}/{re.escape(glovo_city)}/{FOOD_PAGE}\?type=[\w-]+", first)))
    stores, loaded = {}, 0
    for page in [first] + [firecrawl(t) for t in types]:
        loaded += bool(page)
        for name, url in CARD.findall(page):
            if f"/{glovo_city}/stores/" in url:
                stores.setdefault(url, name.strip())
    print(f"  {glovo_city}: сторінок завантажено {loaded} з {len(types) + 1}, закладів {len(stores)}", flush=True)
    return stores


def variants(name):
    """«I love kebab / Я люблю кебаб» -> обидва; без «(Позняки)» і т. п."""
    parts = [re.sub(r"\([^)]*\)", " ", p).strip() for p in re.split(r"\s+/\s+", name or "")]
    return [p for p in parts if len(p) >= 2]


def ukrainian(name):
    """Назва для кандидата: кирилична частина, якщо є («Я люблю кебаб»), інакше як у Glovo."""
    parts = variants(name)
    return next((p for p in parts if re.search(r"[а-яіїєґ]", p, re.I)), parts[0] if parts else name)


def same_name(glovo_name, ours):
    a = latin(ours)
    if len(a) < 3:
        return False
    for v in variants(glovo_name):
        b = latin(v)
        if not b:
            continue
        if a == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.88:
            return True
        short, long_ = sorted((a, b), key=len)
        if len(short) >= 6 and long_.startswith(short):  # «Пузата хата» = «Пузата хата на Подолі»
            return True
    return False


def info_from_page(url):
    """Адреса й графік з вікна «Інформація про заклад» (Firecrawl натискає кнопку в браузері)."""
    text = firecrawl(url, actions=[{"type": "wait", "milliseconds": 3000},
                                   {"type": "click", "selector": INFO_BUTTON},
                                   {"type": "wait", "milliseconds": 2500}], retries=2)
    lines = [l.strip(" \\*#") for l in text.splitlines() if l.strip(" \\*#")]
    address, hours = None, []
    for i, line in enumerate(lines):
        if line == "Адреса" and i + 1 < len(lines) and not address:
            # «вулиця Спаська, 8А 02000 Київ Київ Ukraine» -> до поштового індексу
            address = re.split(r"\s\d{5}\b", lines[i + 1])[0].strip(" ,")[:500]
        m = re.match(r"^([^\W\d_ʼ']+[ʼ']?[^\W\d_]*):\s*(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$", line)
        if m and m.group(1).lower() in DAYS:
            hours.append(f"{DAYS[m.group(1).lower()]} {m.group(2)}-{m.group(3)}")
    week = osm_to_week("; ".join(hours)) if len(hours) == 7 else None
    return address, (json.dumps({"perDay": True, "data": week}, ensure_ascii=False) if week else None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--city", choices=sorted(CITIES))
    parser.add_argument("--no-browser", action="store_true", help="адреса лише з OSM, без «Інформації про заклад»")
    args = parser.parse_args()

    db = get_db()
    cur = db.cursor(dictionary=True)
    cur.execute(CANDIDATES_SQL)
    for sql in DUP_COLUMNS_SQL:
        cur.execute(sql)
    cur.execute("""CREATE TABLE IF NOT EXISTS GlovoMatches (
        RestaurantId VARCHAR(255) NOT NULL PRIMARY KEY, Url VARCHAR(500) NOT NULL, Name VARCHAR(255) NULL, SeenAt DATETIME NOT NULL
    ) DEFAULT CHARSET=utf8mb4""")
    cur.execute("SELECT Id, Name FROM Cities")
    cities = {}
    for c in cur.fetchall():
        slug = (get_localizable_value(c["Name"], "en") or "").lower()
        cities[slug] = (c["Id"], get_localizable_value(c["Name"], "uk") or slug)
    cur.execute("SELECT CONCAT(Id, '') AS Id, Name, CONCAT(City, '') AS City FROM Restaurants WHERE Status IN (0, 1, 3)")
    ours = defaultdict(list)
    for r in cur.fetchall():
        ours[r["City"]].append(r)
    cur.execute("SELECT OsmKey, Name, CONCAT(CityId, '') AS CityId FROM NewVenueCandidates WHERE OsmKey LIKE 'glovo:%'")
    rows = cur.fetchall()
    known = {r["OsmKey"] for r in rows}
    # одна назва в місті - один кандидат (мережа в Glovo буває кількома сторінками: CACAO ×3)
    named = {(latin(r["Name"]), r["CityId"]) for r in rows}

    now = datetime.now()
    write = db.cursor()
    total = {"stores": 0, "matched": 0, "restaurants": 0, "new": 0, "address": 0}
    for slug, glovo_cities in CITIES.items():
        if (args.city and slug != args.city) or slug not in cities:
            continue
        city_id, city_name = cities[slug]
        stores = {}
        for gc in glovo_cities:
            stores.update(city_stores(gc))
        # фільтр - за назвою й адресою сторінки закладу (не за доменом glovoapp.com)
        stores = {u: n for u, n in stores.items() if not NOT_VENUE.search(n + " " + u.rsplit("/stores/", 1)[-1])}
        total["stores"] += len(stores)
        matches = []
        for url, name in sorted(stores.items(), key=lambda x: x[1].lower()):
            hit = [r for r in ours[city_id] if same_name(name, r["Name"])]
            if hit:
                total["matched"] += 1
                total["restaurants"] += len(hit)
                matches += [(r["Id"], url, name[:255]) for r in hit]
                continue
            key = "glovo:" + url.rsplit("/stores/", 1)[1][:58]
            cand = ukrainian(name)[:255]
            if key in known or (latin(cand), city_id) in named:
                continue
            named.add((latin(cand), city_id))
            address = lat = lon = hours = None
            hits = [r for r in osm_search(cand, city_name)
                    if (r.get("type") in FOOD_TYPES or r.get("category") == "amenity")
                    and any(same_name(v, (r.get("namedetails") or {}).get("name") or r.get("name") or "") for v in variants(name))]
            if hits:
                address, lat, lon = address_of(hits[0])[:500], str(hits[0].get("lat") or "")[:32], str(hits[0].get("lon") or "")[:32]
            elif not args.no_browser:
                address, hours = info_from_page(url)
            total["new"] += 1
            total["address"] += bool(address)
            print(f"  + {slug:<8} {cand[:40]:<40} {address or 'адреса невідома'}  {url}", flush=True)
            if not args.dry_run:
                write.execute("""INSERT IGNORE INTO NewVenueCandidates (OsmKey, Keyword, Volume, Name, CityId, Address, Lat, Lon,
                                     OpenHours, SourceUrl, Status, CreatedAt, UpdatedAt)
                                 VALUES (%s, 'з Glovo', 0, %s, %s, %s, %s, %s, %s, %s, 'new', %s, %s)""",
                              (key, cand, city_id, address, lat, lon, hours, url[:500], now, now))
                db.commit()
                known.add(key)
        print(f"  {slug}: у Glovo {len(stores)}, є в нас {len({m[1] for m in matches})} (наших закладів {len(matches)})", flush=True)
        if not args.dry_run and matches:
            write.executemany("""INSERT INTO GlovoMatches (RestaurantId, Url, Name, SeenAt) VALUES (%s, %s, %s, NOW())
                                 ON DUPLICATE KEY UPDATE Url = VALUES(Url), Name = VALUES(Name), SeenAt = NOW()""", matches)
            db.commit()
    if not args.dry_run:
        # позначки, яких у Glovo більше немає (не бачили 60 днів) - прибрати
        write.execute("DELETE FROM GlovoMatches WHERE SeenAt < NOW() - INTERVAL 60 DAY")
        db.commit()
    print(f"\nзакладів у Glovo: {total['stores']}; є в нас: {total['matched']} (наших закладів позначено: {total['restaurants']}); "
          f"нових кандидатів: {total['new']} (з адресою {total['address']})")
    if args.dry_run:
        print("нічого не записано (--dry-run)")
        db.close()
        return
    duplicates(db, False)  # кандидати поруч із нашими закладами - у «Можливі дублі»
    db.close()
    print("Перевірка: «Розсилка» -> фільтр «Є в Glovo»; «Ресторани» -> «Нові заклади»")


if __name__ == "__main__":
    main()
