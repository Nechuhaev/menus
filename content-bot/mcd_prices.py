"""Ціни McDonald's з Glovo (Київ) - усім закладам McDonald's на сайті. Кодом, без AI.

На сайті McDonald's цін немає; у Glovo вони є (ціни доставки - можуть бути трохи вищі, ніж у ресторані).
1. Сторінка McDonald's у Glovo (Київ) - через Firecrawl (FIRECRAWL_API_KEY, ~1 кредит) або збережена в браузері
   сторінка content-bot/mcdonalds/glovo*.md|html (--file).
2. Пари «назва - ціна» (без «… Меню», Хеппі Міл, благодійності, іграшок).
3. Зіставлення з нашими стравами: назва без ®, «шт», об'єму («250 мл»), латинських літер-двійників (Glovo пише «сiк»),
   розмір «мала/малий/маленька» - одне; схожість >= 0.88 лише за того самого розміру.
4. --apply: ціна - у Dishes і DishVariations усіх закладів з меню «mcdonalds://ua». Синхронізація ціни не затре:
   у меню McDonald's цін немає, а порожня ціна наявну не змінює.

Запуск:  python3 mcd_prices.py              # показати зіставлення, нічого не писати
         python3 mcd_prices.py --apply      # записати ціни
         python3 mcd_prices.py --file mcdonalds/glovo.md   # зі збереженої сторінки
"""
import argparse
import difflib
import html
import os
import re

import requests

from sync_restaurants import get_db

GLOVO_URL = "https://glovoapp.com/uk/ua/kyiv-right-bank/stores/mcdonald-s-kie"
MENU_LINK = "mcdonalds://ua"
SKIP = re.compile(r"\bменю\b|хеппі міл|благодійн|іграшк|книга", re.I)
LOOKALIKE = str.maketrans("aceiopxyACEIOPXYk", "асеіорхуАСЕІОРХУк")
SIZE = {"маленька": "мала", "маленький": "мала", "малий": "мала", "мале": "мала", "мала": "мала",
        "середня": "середня", "середній": "середня", "середнє": "середня",
        "велика": "велика", "великий": "велика", "велике": "велика"}
PRICE = re.compile(r"^([\d\s ]+),(\d\d)\s*₴$")


def norm(name):
    s = (name or "").translate(LOOKALIKE).lower().replace("®", "").replace("’", "'").replace("\xa0", " ")
    s = re.sub(r"\d+\s*мл\b", "", s)
    s = re.sub(r"\bшт\.?", "", s)
    s = s.replace("(без наповнювачів)", "")
    s = re.sub(r"[«»\"“”.,()]", " ", s)
    s = re.sub(r"^соус\s+", "", s.strip())
    return " ".join(SIZE.get(w, w) for w in s.split())


def size_of(key):
    return next((w for w in key.split() if w in ("мала", "середня", "велика")), None)


def glovo_markdown(path=None):
    if path:
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
        if path.lower().endswith((".html", ".htm")):  # збережена в браузері сторінка -> рядки тексту
            text = html.unescape(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I))
            text = re.sub(r"<[^>]+>", "\n", text)
        return text
    key = os.environ.get("FIRECRAWL_API_KEY")
    if not key:
        raise SystemExit("FIRECRAWL_API_KEY немає в .env - збережіть сторінку Glovo в браузері й запустіть з --file")
    r = requests.post("https://api.firecrawl.dev/v2/scrape", timeout=120, headers={"Authorization": f"Bearer {key}"},
                      json={"url": GLOVO_URL, "formats": ["markdown"], "onlyMainContent": True})
    r.raise_for_status()
    return (r.json().get("data") or {}).get("markdown") or ""


def glovo_prices(text):
    """{нормалізована назва: ціна}: рядок ціни «274,00 ₴» - ціна найближчої назви вище (не картинки)."""
    lines = [l.strip() for l in text.splitlines()]
    prices = {}
    for i, line in enumerate(lines):
        m = PRICE.match(line)
        if not m:
            continue
        j = i - 1
        while j >= 0 and (not lines[j] or lines[j].startswith("![")):
            j -= 1
        name = re.sub(r"^#+\s*", "", lines[j]) if j >= 0 else ""
        if name and not SKIP.search(name):
            prices.setdefault(norm(name), float(re.sub(r"\D", "", m.group(1))))
    return prices


def match(names, prices):
    """{наша назва: (ціна, як зіставлено)}."""
    out = {}
    for name in names:
        key = norm(name)
        if key in prices:
            out[name] = (prices[key], "точно")
            continue
        for cand in difflib.get_close_matches(key, list(prices), n=3, cutoff=0.88):
            if size_of(cand) == size_of(key):  # «мале» не бере ціну «великого»
                out[name] = (prices[cand], f"схоже: {cand}")
                break
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--file", help="збережена сторінка McDonald's у Glovo (.md або .html)")
    args = parser.parse_args()

    prices = glovo_prices(glovo_markdown(args.file))
    if len(prices) < 20:
        raise SystemExit(f"на сторінці Glovo знайдено лише {len(prices)} цін - сторінка не та чи не завантажилась")
    db = get_db()
    cur = db.cursor(dictionary=True)
    cur.execute("""SELECT d.Id, d.Name, d.Price, CONCAT(d.RestaurantId, '') AS RestaurantId FROM Dishes d
                   JOIN RestaurantMenuLinks ml ON ml.RestaurantId = d.RestaurantId
                   WHERE ml.Url = %s AND d.Status = 0""", (MENU_LINK,))
    dishes = cur.fetchall()
    from sync_restaurants import get_localizable_value
    names = {}
    for d in dishes:
        names.setdefault(get_localizable_value(d["Name"], "uk") or d["Name"], []).append(d)
    found = match(list(names), prices)
    for name in sorted(names):
        if name in found:
            price, how = found[name]
            print(f"  {price:>7.0f} ₴  {name}" + ("" if how == "точно" else f"   ({how})"))
    missing = sorted(n for n in names if n not in found)
    print(f"\nцін у Glovo: {len(prices)}; наших страв McDonald's: {len(names)}; з ціною: {len(found)}; без ціни: {len(missing)}")
    if missing:
        print("без ціни (у Glovo немає): " + ", ".join(missing))
    if not args.apply:
        print("нічого не записано; запишіть з --apply")
        db.close()
        return
    write = db.cursor()
    changed = 0
    for name, (price, _) in found.items():
        for d in names[name]:
            if float(d["Price"] or 0) != price:
                write.execute("UPDATE Dishes SET Price = %s WHERE Id = %s", (price, d["Id"]))
                write.execute("UPDATE DishVariations SET Price = %s WHERE DishId = %s", (price, d["Id"]))
                changed += 1
    db.commit()
    db.close()
    print(f"записано цін: {changed} (страв у всіх закладах McDonald's). Сторінки оновляться з кешу Cloudflare за 30 хв.")


if __name__ == "__main__":
    main()
