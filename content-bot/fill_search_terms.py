"""Пошукові слова (SearchTerms) для всіх закладів і страв. Кодом, без AI.

Пошук і підказки на сайті шукають у RestaurantSeo.SearchTerms і DishSeo.SearchTerms. Заклади й страви,
створені не через сайт (content-bot, імпорт), бувають з порожніми словами - тоді їх не знайти.
Скрипт знаходить такі записи і заповнює: назва (усі мови), назва без апострофів, транслітерація, адреса сторінки.
Заклад, перейменований після створення, - нова назва дописується до наявних слів.
Активна страва без сторінки (немає рядка DishSeo) - сторінка створюється, як це робить сайт (MenuSyncService):
адреса - транслітерація назви, унікальна в межах закладу.

Запуск:  python3 fill_search_terms.py            # лише звіт, нічого не пише
         python3 fill_search_terms.py --apply    # заповнити
"""
import argparse
import json
import re
import uuid

from dish_city_pages import slugify
from sync_restaurants import get_db

BATCH = 1000


def names(value):
    """Усі мовні значення з JSON {"Values": [...]} або сам рядок."""
    try:
        parsed = json.loads(value or "")
        if isinstance(parsed, dict):
            return [v.get("Value") for v in parsed.get("Values") or [] if (v.get("Value") or "").strip()]
    except (json.JSONDecodeError, TypeError):
        pass
    return [value] if (value or "").strip() else []


def terms(all_names, url):
    parts = []
    for n in all_names:
        n = n.strip()
        parts += [n, re.sub(r"['’`ʼ]", "", n), slugify(n.lower()).replace("-", " ")]
    parts.append(url or "")
    seen, out = set(), []
    for p in parts:
        key = p.lower().strip()
        if key and key not in seen:
            seen.add(key)
            out.append(p.strip())
    return " ".join(out)


def plain(text):
    return " ".join(re.sub(r"['’`ʼ]", "", (text or "").lower()).split())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = get_db()
    cur = db.cursor(dictionary=True)
    write = db.cursor()

    # --- заклади ---
    cur.execute("""SELECT CONCAT(s.Id, '') AS SeoId, r.Name, s.Url, s.SearchTerms, r.Status FROM Restaurants r
                   JOIN RestaurantSeo s ON s.ItemId = r.Id""")
    empty, renamed, updates, renamed_names = 0, 0, [], []
    for row in cur.fetchall():
        current = (row["SearchTerms"] or "").strip()
        if not current:
            empty += 1
            updates.append((terms(names(row["Name"]), row["Url"]), row["SeoId"]))
        elif not all(plain(n) in plain(current) for n in names(row["Name"])):
            renamed += 1
            renamed_names.append(f"{row['Name']} [{len(current)} симв.]")
            # нова назва - на початок: довгі слова поле обрізає з кінця
            updates.append((terms(names(row["Name"]), "") + " " + current, row["SeoId"]))
    cur.execute("SELECT COUNT(*) AS n FROM Restaurants r LEFT JOIN RestaurantSeo s ON s.ItemId = r.Id WHERE s.Id IS NULL AND r.Status = 0")
    no_seo = cur.fetchone()["n"]
    print(f"заклади: порожні пошукові слова - {empty}; назви немає в словах (перейменовані) - {renamed}; "
          f"активних без сторінки (RestaurantSeo) - {no_seo}")
    if renamed_names:
        print("  приклади: " + "; ".join(renamed_names[:8]))
    if args.apply and updates:
        for i in range(0, len(updates), BATCH):
            write.executemany("UPDATE RestaurantSeo SET SearchTerms = %s WHERE Id = %s", updates[i:i + BATCH])
            db.commit()

    # --- страви ---
    cur.execute("""SELECT CONCAT(s.Id, '') AS SeoId, d.Name, s.Url FROM DishSeo s JOIN Dishes d ON d.Id = s.ItemId
                   WHERE IFNULL(TRIM(s.SearchTerms), '') = ''""")
    rows = cur.fetchall()
    cur.execute("""SELECT COUNT(*) AS n FROM Dishes d LEFT JOIN DishSeo s ON s.ItemId = d.Id
                   WHERE s.Id IS NULL AND d.Status = 0""")
    dish_no_seo = cur.fetchone()["n"]
    print(f"страви: порожні пошукові слова - {len(rows)}; активних без сторінки (DishSeo) - {dish_no_seo}")
    if rows:
        print("  приклади: " + "; ".join(f"{r['Name'] or '(без назви)'} /{r['Url'] or ''}" for r in rows[:8]))
    if args.apply and rows:
        updates = [(terms(names(r["Name"]), r["Url"]), r["SeoId"]) for r in rows if terms(names(r["Name"]), r["Url"])]
        if len(updates) < len(rows):
            print(f"  без назви й адреси (нема чим заповнити): {len(rows) - len(updates)} - " +
                  ", ".join(r["SeoId"] for r in rows if not terms(names(r["Name"]), r["Url"]))[:500])
        for i in range(0, len(updates), BATCH):
            write.executemany("UPDATE DishSeo SET SearchTerms = %s WHERE Id = %s", updates[i:i + BATCH])
            db.commit()

    # --- активні страви без сторінки: створити DishSeo ---
    cur.execute("""SELECT CONCAT(d.Id, '') AS Id, CONCAT(d.RestaurantId, '') AS RestaurantId, d.Name FROM Dishes d
                   LEFT JOIN DishSeo s ON s.ItemId = d.Id WHERE s.Id IS NULL AND d.Status = 0""")
    missing = cur.fetchall()
    if missing:
        cur.execute("SELECT CONCAT(RestaurantId, '') AS RestaurantId, Url FROM DishSeo WHERE RestaurantId IN (%s)"
                    % ",".join(["%s"] * len({m["RestaurantId"] for m in missing})), tuple({m["RestaurantId"] for m in missing}))
        taken = {}
        for r in cur.fetchall():
            taken.setdefault(r["RestaurantId"], set()).add(r["Url"])
        empty = json.dumps({"Values": []})
        inserts = []
        for m in missing:
            all_names = names(m["Name"])
            from sync_restaurants import get_localizable_value
            main_name = get_localizable_value(m["Name"], "uk") or get_localizable_value(m["Name"], "ru") or (all_names or ["strava"])[0]
            base = re.sub(r"[^a-z0-9]+", "-", slugify(main_name.lower())).strip("-") or "strava"
            used = taken.setdefault(m["RestaurantId"], set())
            url, n = base, 2
            while url in used:
                url, n = f"{base}-{n}", n + 1
            used.add(url)
            inserts.append((str(uuid.uuid4()), m["Id"], m["RestaurantId"], url, empty, empty, empty, "", "", terms(all_names, url)))
        print(f"сторінок для страв без сторінки: {len(inserts)}" + ("" if args.apply else f" (приклад: {inserts[0][3]})"))
        if args.apply:
            write.executemany("""INSERT INTO DishSeo (Id, ItemId, RestaurantId, Url, Header, Title, Description, Keywords, SeoText, SearchTerms)
                                 VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", inserts)
            db.commit()

    if not args.apply:
        print("нічого не записано; заповнити - з --apply")
    else:
        print("заповнено. Пошук знаходить їх одразу (без кешу).")
    if no_seo:
        print("! активні заклади без сторінки пошук не знайде - напишіть, скільки їх, розберемось окремо")
    db.close()


if __name__ == "__main__":
    main()
