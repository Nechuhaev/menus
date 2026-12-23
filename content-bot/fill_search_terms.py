"""Пошукові слова (SearchTerms) для всіх закладів і страв. Кодом, без AI.

Пошук і підказки на сайті шукають у RestaurantSeo.SearchTerms і DishSeo.SearchTerms. Заклади й страви,
створені не через сайт (content-bot, імпорт), бувають з порожніми словами - тоді їх не знайти.
Скрипт знаходить такі записи і заповнює: назва (усі мови), назва без апострофів, транслітерація, адреса сторінки.
Заклад, перейменований після створення, - нова назва дописується до наявних слів.

Запуск:  python3 fill_search_terms.py            # лише звіт, нічого не пише
         python3 fill_search_terms.py --apply    # заповнити
"""
import argparse
import json
import re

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
    return re.sub(r"['’`ʼ]", "", (text or "").lower())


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
    empty, renamed, updates = 0, 0, []
    for row in cur.fetchall():
        current = (row["SearchTerms"] or "").strip()
        if not current:
            empty += 1
            updates.append((terms(names(row["Name"]), row["Url"]), row["SeoId"]))
        elif not all(plain(n) in plain(current) for n in names(row["Name"])):
            renamed += 1
            updates.append((current + " " + terms(names(row["Name"]), ""), row["SeoId"]))
    cur.execute("SELECT COUNT(*) AS n FROM Restaurants r LEFT JOIN RestaurantSeo s ON s.ItemId = r.Id WHERE s.Id IS NULL AND r.Status = 0")
    no_seo = cur.fetchone()["n"]
    print(f"заклади: порожні пошукові слова - {empty}; назви немає в словах (перейменовані) - {renamed}; "
          f"активних без сторінки (RestaurantSeo) - {no_seo}")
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
    if args.apply and rows:
        updates = [(terms(names(r["Name"]), r["Url"]), r["SeoId"]) for r in rows]
        for i in range(0, len(updates), BATCH):
            write.executemany("UPDATE DishSeo SET SearchTerms = %s WHERE Id = %s", updates[i:i + BATCH])
            db.commit()

    if not args.apply:
        print("нічого не записано; заповнити - з --apply")
    else:
        print("заповнено. Пошук знаходить їх одразу (без кешу).")
    if no_seo or dish_no_seo:
        print("! записи без сторінки пошук не знайде взагалі - напишіть, скільки їх, розберемось окремо")
    db.close()


if __name__ == "__main__":
    main()
