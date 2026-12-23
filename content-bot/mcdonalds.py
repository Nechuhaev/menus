"""McDonald's Україна: ресторани в наших містах - сторінки закладів з меню. Кодом, без AI.

1. Ресторани - з OpenStreetMap (Overpass, відкриті дані): бренд McDonald's (brand:wikidata=Q38076) навколо центру
   наших міст (Київ, Львів, Одеса, Харків, Дніпро); якщо в OSM указано місто (addr:city) - лише наше. Адреса, координати,
   години (opening_hours), телефон. Без вулиці в OSM заклад пропускається (видно в звіті).
2. Наявні на сайті McDonald's (до 150 м) не створюються вдруге - лише прив'язуються до точки OSM.
3. Новий заклад: Restaurants, RestaurantInfo, RestaurantSeo (сторінка mcdonalds-<вулиця-номер>),
   посилання на меню «mcdonalds://ua» у RestaurantMenuLinks.
4. Меню - menu_platforms.read_mcdonalds зі збережених адміном сторінок сайту McDonald's (content-bot/mcdonalds/*.html;
   сайт закриває автоматичні запити): sync_restaurants.py пропонує страви в «Звіти», адмін підтверджує один раз
   «разом із філіями» (філії - за однаковим сайтом). Мережу (/merezha/...) складе venue_types.py.
5. McdStores (точка OSM -> наш заклад): повторний запуск додає лише нові, а зниклі з OSM показує (не закриває сам).

Запуск:  python3 mcdonalds.py --dry-run   # показати, нічого не записувати
         python3 mcdonalds.py             # створити нові заклади
"""
import argparse
import json
import math
import re
import time
import uuid
from datetime import datetime

import requests

from dish_city_pages import slugify
from sync_restaurants import NOMINATIM_USER_AGENT, get_db, get_localizable_value, normalize_name, osm_to_week

# публічні сервери Overpass: головний часто перевантажений (502/504/429) - повтор і дзеркала
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]


def overpass(query, label=""):
    """Відповідь Overpass; кожна спроба - в журнал (публічні сервери бувають повільні, щоб не здавалось, що зависло)."""
    last = None
    for attempt in range(3):
        for url in OVERPASS:
            host = url.split("/")[2]
            print(f"  OSM {label}: {host} (спроба {attempt + 1})...", flush=True)
            try:
                r = requests.post(url, data={"data": query}, headers={"User-Agent": NOMINATIM_USER_AGENT}, timeout=(10, 100))
                if r.status_code == 200:
                    return r.json()
                last = f"{host}: {r.status_code}"
            except (requests.RequestException, ValueError) as e:
                last = f"{host}: {type(e).__name__}"
            print(f"    не вийшло ({last})", flush=True)
        time.sleep(15 * (attempt + 1))
    raise SystemExit(f"Overpass не відповідає ({last}) - спробуйте пізніше")
NAME = "McDonald's"
WEBSITE = "https://www.mcdonalds.com/ua/uk-ua.html"
MENU_LINK = "mcdonalds://ua"
CUISINE = "Американська кухня, фастфуд"
# наші міста: slug -> (назви для addr:city, центр, радіус пошуку в метрах - межі міста без передмість)
CITIES = {
    "kyiv": ({"київ", "киев", "kyiv", "kiev"}, (50.45, 30.52), 17000),
    "lviv": ({"львів", "львов", "lviv"}, (49.84, 24.03), 9000),
    "odesa": ({"одеса", "одесса", "odesa", "odessa"}, (46.46, 30.72), 12000),
    "kharkiv": ({"харків", "харьков", "kharkiv"}, (49.99, 36.25), 12000),
    "dnipro": ({"дніпро", "днепр", "dnipro"}, (48.46, 35.03), 13000),
}
SAME_PLACE_METERS = 150
SAME_STORE_METERS = 80   # точки OSM ближче - один ресторан
NOT_STREET = re.compile(r"\bmc|макдон|драйв|\bdrive\b", re.I)  # не «Макаренка»

TABLE_SQL = """CREATE TABLE IF NOT EXISTS McdStores (
    StoreId VARCHAR(64) NOT NULL PRIMARY KEY,
    RestaurantId VARCHAR(255) NOT NULL,
    Address VARCHAR(500) NULL,
    SeenAt DATETIME NOT NULL
) DEFAULT CHARSET=utf8mb4"""


STREET_WORDS = re.compile(r"\b(вулиця|вул|проспект|просп|пр-т|бульвар|бульв|площа|пл|шосе|провулок|пров|набережна|узвіз|майдан|траса)\b\.?", re.I)


def page_slug(address):
    """«вулиця Софіївська, 1/2» -> «mcdonalds-sofiivska-1-2»."""
    slug = slugify(normalize_name(STREET_WORDS.sub(" ", (address or "").replace("ʼ", "").replace("'", "").replace("’", ""))))
    return "mcdonalds-" + re.sub(r"-+", "-", re.sub(r"[^a-z0-9-]", "", slug)).strip("-")[:50].strip("-")


def reverse_address(lat, lon):
    """Вулиця, номер і місто за координатами (Nominatim, OSM) - для точок без адреси в тегах."""
    try:
        r = requests.get("https://nominatim.openstreetmap.org/reverse", timeout=30, headers={"User-Agent": NOMINATIM_USER_AGENT},
                         params={"lat": lat, "lon": lon, "format": "jsonv2", "zoom": 18, "addressdetails": 1, "accept-language": "uk"})
        time.sleep(1.1)  # правила Nominatim: не частіше 1 запиту на секунду
        a = (r.json() or {}).get("address") or {} if r.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        return None, None, None
    street = a.get("road") or a.get("pedestrian") or a.get("square")
    return street, a.get("house_number"), (a.get("city") or a.get("town") or a.get("village") or "").lower()


def meters(lat1, lon1, lat2, lon2):
    p = math.pi / 180
    a = (math.sin((lat2 - lat1) * p / 2) ** 2
         + math.cos(lat1 * p) * math.cos(lat2 * p) * math.sin((lon2 - lon1) * p / 2) ** 2)
    return 12742000 * math.asin(math.sqrt(a))


def stores():
    """{точка OSM: ресторан} у наших містах; друге значення - скільки пропущено без адреси."""
    found, no_street = {}, 0
    for slug, (names, (lat, lon), radius) in CITIES.items():
        # бренд або назва (частина точок без brand:wikidata); лише точні значення тегів у прямокутнику -
        # вони йдуть через індекс (регулярний вираз по колу перебирав усе місто й не встигав)
        dlat, dlon = radius / 111000, radius / (111000 * math.cos(math.radians(lat)))
        bbox = f"{lat - dlat:.4f},{lon - dlon:.4f},{lat + dlat:.4f},{lon + dlon:.4f}"
        filters = ['["brand:wikidata"="Q38076"]'] + [f'["{tag}"="{value}"]' for tag in ("brand", "name", "name:uk", "name:en")
                                                    for value in ("McDonald's", "McDonald’s", "Макдональдз", "МакДональдз")]
        query = "[out:json][timeout:90];(" + "".join(f"nwr{f}({bbox});" for f in filters) + ");out center tags;"
        elements = overpass(query, slug).get("elements") or []
        print(f"    {slug}: точок в OSM {len(elements)}", flush=True)
        # спершу точки з повною адресою: з дублів (точка й контур будівлі того самого ресторану) лишається найкраща
        elements.sort(key=lambda el: (not (el.get("tags") or {}).get("addr:housenumber"),
                                      not (el.get("tags") or {}).get("addr:street")))
        kept = []  # координати вже взятих у цьому місті
        for el in elements:
            tags = el.get("tags") or {}
            if any(k.startswith(("disused:", "was:", "abandoned:")) for k in tags) or tags.get("end_date") \
                    or (tags.get("opening_hours") or "").strip().lower() in ("closed", "off"):
                continue  # позначено в OSM як закритий
            city = (tags.get("addr:city") or "").strip().lower()
            if city and city not in names:
                continue  # передмістя (Бровари, Вишневе) - не наше місто
            point = el if "lat" in el else (el.get("center") or {})
            key = f"{el.get('type')}/{el.get('id')}"
            if key in found or point.get("lat") is None:
                continue
            if any(meters(point["lat"], point["lon"], a, b) <= SAME_STORE_METERS for a, b in kept):
                continue  # той самий ресторан (точка + будівля, McCafe поруч)
            street = (tags.get("addr:street:uk") or tags.get("addr:street") or "").strip()
            if NOT_STREET.search(street):
                street = ""  # «McДрайв» у полі вулиці - не вулиця
            house = (tags.get("addr:housenumber") or "").strip()
            if not street:
                # адреса за координатами; місто звідти ж - передмістя відсіюються
                print(f"    адреса за координатами {point['lat']:.5f},{point['lon']:.5f}...", flush=True)
                street, house, rev_city = reverse_address(point["lat"], point["lon"])
                if rev_city and rev_city not in names:
                    continue
                street, house = (street or "").strip(), (house or "").strip()
                if not street or NOT_STREET.search(street):
                    no_street += 1
                    continue
            house = re.split(r"[;,]", house)[0].strip()  # «9-Б;09» -> «9-Б»
            kept.append((point["lat"], point["lon"]))
            found[key] = {"id": key, "city": slug, "address": f"{street}, {house}" if house else street,
                          "phone": (tags.get("phone") or tags.get("contact:phone") or "").strip(),
                          "lat": point.get("lat"), "lon": point.get("lon"),
                          "hours": (tags.get("opening_hours") or "").strip()}
        time.sleep(2)  # Overpass: не частіше
    return found, no_street


def fill_photos(dry_run):
    """Фото страв McDonald's: кожне - один раз у Spaces, потім усім закладам мережі, де в страви фото ще немає.
    (Підтверджені у «Звітах» страви створюються без фото; синхронізація дотягувала б їх по одному закладу на ніч.)"""
    from menu_platforms import platform_menu
    from sync_restaurants import get_localizable_value, upload_photo_to_spaces
    images = {d["name"]: d["image_url"] for d in platform_menu(MENU_LINK) or [] if d.get("image_url")}
    db = get_db()
    cur = db.cursor(dictionary=True)
    cur.execute("""SELECT d.Id, d.Name FROM Dishes d JOIN RestaurantMenuLinks ml ON ml.RestaurantId = d.RestaurantId
                   WHERE ml.Url = %s AND d.Status = 0 AND (d.PhotoLink IS NULL OR d.PhotoLink = '' OR d.PhotoLink = '[]')""",
                (MENU_LINK,))
    by_name = {}
    for d in cur.fetchall():
        by_name.setdefault(get_localizable_value(d["Name"], "uk") or d["Name"], []).append(d["Id"])
    todo = {n: ids for n, ids in by_name.items() if n in images}
    print(f"страв McDonald's без фото: {sum(len(v) for v in by_name.values())} ({len(by_name)} назв); фото є для {len(todo)} назв")
    if dry_run:
        print("нічого не записано (--dry-run)")
        db.close()
        return
    write, done, failed = db.cursor(), 0, 0
    for name, ids in todo.items():
        try:
            r = requests.get(images[name], timeout=30, headers={"User-Agent": NOMINATIM_USER_AGENT})
            r.raise_for_status()
            link = json.dumps([upload_photo_to_spaces(r.content)])
        except Exception as e:
            failed += 1
            print(f"  ! {name}: {e}")
            continue
        write.executemany("UPDATE Dishes SET PhotoLink = %s WHERE Id = %s", [(link, i) for i in ids])
        db.commit()
        done += len(ids)
        print(f"  + {name}: {len(ids)} закладів", flush=True)
    db.close()
    print(f"\nфото поставлено: {done} страв; не завантажилось: {failed} назв. Сторінки оновляться з кешу Cloudflare за 30 хв.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--photos", action="store_true", help="фото страв усім McDonald's (кожне фото - один раз)")
    args = parser.parse_args()
    if args.photos:
        fill_photos(args.dry_run)
        return

    found, no_street = stores()
    db = get_db()
    cur = db.cursor(dictionary=True)
    cur.execute(TABLE_SQL)
    cur.execute("SELECT Id, Name FROM Cities")
    city_id = {(get_localizable_value(c["Name"], "en") or "").lower(): c["Id"] for c in cur.fetchall()}
    cur.execute("SELECT StoreId, RestaurantId FROM McdStores")
    known = {r["StoreId"]: r["RestaurantId"] for r in cur.fetchall()}
    # McDonald's, що вже є на сайті (додані раніше вручну чи ботом)
    cur.execute("""SELECT CONCAT(r.Id, '') AS Id, CONCAT(r.City, '') AS City, ri.GpsLatitude AS Lat, ri.GpsLongitude AS Lon
                   FROM Restaurants r LEFT JOIN RestaurantInfo ri ON ri.RestaurantId = r.Id
                   WHERE r.Status IN (0, 1, 3) AND (LOWER(r.Name) LIKE '%%mcdonald%%' OR LOWER(r.Name) LIKE '%%макдональд%%')""")
    existing = cur.fetchall()
    cur.execute("SELECT Url FROM RestaurantSeo")
    slugs = {r["Url"] for r in cur.fetchall()}

    def existing_near(store):
        for e in existing:
            try:
                if e["City"] == city_id.get(store["city"]) and e["Lat"] and store["lat"] is not None \
                        and meters(float(e["Lat"]), float(e["Lon"]), store["lat"], store["lon"]) <= SAME_PLACE_METERS:
                    return e["Id"]
            except (TypeError, ValueError):
                continue
        return None

    now = datetime.now()
    empty = json.dumps({"Values": []})
    write = db.cursor()
    created = linked = 0
    by_city = {}
    for store in sorted(found.values(), key=lambda s: (s["city"], s["address"])):
        by_city[store["city"]] = by_city.get(store["city"], 0) + 1
        if store["id"] in known:
            continue
        near = existing_near(store)
        if near:
            print(f"  уже є на сайті: {store['city']} {store['address']}")
            linked += 1
            if not args.dry_run:
                write.execute("INSERT IGNORE INTO McdStores (StoreId, RestaurantId, Address, SeenAt) VALUES (%s, %s, %s, NOW())",
                              (store["id"], near, store["address"][:500]))
            continue
        rid = str(uuid.uuid4())
        base = page_slug(store["address"])
        if base == "mcdonalds-":
            base += store["id"]
        slug = next(s for s in (base, f"{base}-{store['city']}", f"{base}-{rid[:4]}") if s not in slugs)
        slugs.add(slug)
        week = osm_to_week(store["hours"]) if store["hours"] else None
        hours = json.dumps({"perDay": True, "data": week}, ensure_ascii=False) if week else ""
        address = json.dumps({"Values": [{"Locale": "uk", "Value": store["address"]}]}, ensure_ascii=False)
        cuisine = json.dumps({"Values": [{"Locale": "uk", "Value": CUISINE}]}, ensure_ascii=False)
        print(f"  + {store['city']:<8} {store['address'][:50]:<50} /{slug}")
        created += 1
        if args.dry_run:
            continue
        write.execute("""INSERT INTO Restaurants (Id, Name, Email, Phone, Address, City, Status, UpdateDate, CreateDate,
                                                  Moderated, IsModeratable)
                         VALUES (%s, %s, '', %s, %s, %s, 0, %s, %s, 1, 0)""",
                      (rid, NAME, store["phone"][:100], store["address"][:500], city_id[store["city"]], now, now))
        write.execute("""INSERT INTO RestaurantInfo (Id, RestaurantId, Photos, Website, OpenHours, UserAllowedAddMenu,
                                                     UserAllowedOpenMenu, UserAllowedAddDishes, IsFeatured, ShowOnIndex,
                                                     Currency, ShortInfo, FullInfo, Cuisine, DisplayAddress, GpsLatitude, GpsLongitude)
                         VALUES (%s, %s, '[]', %s, %s, 1, 1, 1, 0, 0, '₴', %s, %s, %s, %s, %s, %s)""",
                      (str(uuid.uuid4()), rid, WEBSITE, hours, empty, empty, cuisine, address,
                       str(store["lat"] or ""), str(store["lon"] or "")))
        write.execute("""INSERT INTO RestaurantSeo (Id, ItemId, Url, Header, Title, Description, Keywords, SearchTerms, SeoText, Tags)
                         VALUES (%s, %s, %s, %s, %s, %s, '', %s, '', '')""",
                      (str(uuid.uuid4()), rid, slug, empty, empty, empty, f"McDonald's Макдональдз Макдональдс mcdonalds {slug}"))
        write.execute("""INSERT INTO RestaurantMenuLinks (RestaurantId, Url, UpdatedAt) VALUES (%s, %s, NOW())
                         ON DUPLICATE KEY UPDATE Url = VALUES(Url), UpdatedAt = NOW()""", (rid, MENU_LINK))
        write.execute("INSERT INTO McdStores (StoreId, RestaurantId, Address, SeenAt) VALUES (%s, %s, %s, NOW())",
                      (store["id"], rid, store["address"][:500]))
        db.commit()
    gone = [s for s in known if s not in found]
    if not args.dry_run:
        write.executemany("UPDATE McdStores SET SeenAt = NOW() WHERE StoreId = %s", [(s,) for s in found if s in known])
        db.commit()
    print(f"\nресторанів McDonald's у наших містах (OSM): {len(found)} {by_city}; нових: {created}; уже були на сайті: {linked}; "
          f"без вулиці в OSM (пропущено): {no_street}")
    if gone:
        print(f"зникли з OSM (можливо, закрились - перевірте в адмінці): {len(gone)}")
        cur.execute("SELECT m.StoreId, m.Address FROM McdStores m WHERE m.StoreId IN (" + ",".join(["%s"] * len(gone)) + ")", gone)
        for r in cur.fetchall():
            print(f"  - {r['Address']}")
    print("нічого не записано (--dry-run)" if args.dry_run else
          "далі: збережіть сторінки меню McDonald's у content-bot/mcdonalds/, sync_restaurants.py запропонує меню -> «Звіти», підтвердіть «разом із філіями»; venue_types.py складе мережу")
    db.close()


if __name__ == "__main__":
    main()
