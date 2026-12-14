"""Статистика соцмереж -> адмінка «Соцмережі» (/admin/social) без ручного імпорту JSON.

Щоденне завдання постингу (Claude) після публікації знімає цифри постів Facebook / Instagram і кладе їх
у репозиторій: smm/stats/YYYY-MM-DD.json (формат імпорту /admin/social, див. smm/README.md, розділ 4).
Цей скрипт бере найсвіжіший такий файл з GitHub (репозиторій публічний, токен не потрібен) і записує
пости в таблицю SocialPosts - ту саму, що читає адмінка. Повторний запуск оновлює цифри (ключ - мережа + id поста).

Налаштування (необов'язково, у .env): SOCIAL_STATS_REPO (за замовчуванням Nechuhaev/menus),
SOCIAL_STATS_REF - гілка (за замовчуванням claude/loving-pascal-204tgv).

Запуск:  python3 social_import.py --dry-run   # показати, що буде записано
         python3 social_import.py             # записати (cron щодня о 11:30 за Києвом, після постингу)
"""
import argparse
import json
import os
import re
import urllib.request
from datetime import datetime

from sync_restaurants import get_db

REPO = os.getenv("SOCIAL_STATS_REPO", "Nechuhaev/menus")
REF = os.getenv("SOCIAL_STATS_REF", "claude/loving-pascal-204tgv")
NETWORKS = {"facebook", "instagram", "tiktok"}
AUDIENCES = {"guests", "venues"}
STATS_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.json$")

TABLE_SQL = """CREATE TABLE IF NOT EXISTS SocialPosts (
    Network VARCHAR(20) NOT NULL,
    PostId VARCHAR(100) NOT NULL,
    Url VARCHAR(500) NULL,
    PublishedAt DATETIME NOT NULL,
    Format VARCHAR(20) NULL,
    Audience VARCHAR(20) NULL,
    Rubric VARCHAR(100) NULL,
    Text TEXT NULL,
    Views INT NOT NULL DEFAULT 0,
    Reach INT NOT NULL DEFAULT 0,
    Likes INT NOT NULL DEFAULT 0,
    Comments INT NOT NULL DEFAULT 0,
    Shares INT NOT NULL DEFAULT 0,
    Saves INT NOT NULL DEFAULT 0,
    SiteClicks INT NOT NULL DEFAULT 0,
    UpdatedAt DATETIME NOT NULL,
    PRIMARY KEY (Network, PostId)
) DEFAULT CHARSET=utf8mb4"""

# як у SocialStatsService.Upsert: формат, аудиторія, рубрика й текст не затираються порожнім,
# переходи на сайт ніколи не зменшуються
UPSERT_SQL = """INSERT INTO SocialPosts (Network, PostId, Url, PublishedAt, Format, Audience, Rubric, Text,
    Views, Reach, Likes, Comments, Shares, Saves, SiteClicks, UpdatedAt)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE Url = VALUES(Url), PublishedAt = VALUES(PublishedAt),
    Format = COALESCE(VALUES(Format), Format), Audience = COALESCE(VALUES(Audience), Audience),
    Rubric = COALESCE(VALUES(Rubric), Rubric), Text = COALESCE(VALUES(Text), Text),
    Views = VALUES(Views), Reach = VALUES(Reach), Likes = VALUES(Likes), Comments = VALUES(Comments),
    Shares = VALUES(Shares), Saves = VALUES(Saves),
    SiteClicks = GREATEST(VALUES(SiteClicks), SiteClicks), UpdatedAt = VALUES(UpdatedAt)"""


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "tipmymenu-content-bot", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8")


def latest_stats():
    """Повертає (ім'я файлу, список постів) для найновішого smm/stats/YYYY-MM-DD.json."""
    listing = json.loads(fetch(f"https://api.github.com/repos/{REPO}/contents/smm/stats?ref={REF}"))
    names = sorted(x["name"] for x in listing if STATS_FILE.match(x["name"]))
    if not names:
        return None, []
    name = names[-1]
    raw = fetch(f"https://raw.githubusercontent.com/{REPO}/{REF}/smm/stats/{name}")
    return name, json.loads(raw)


def to_row(p, now):
    network = (p.get("network") or "").lower()
    post_id = str(p.get("postId") or "").strip()
    try:
        published = datetime.fromisoformat(str(p.get("publishedAt"))[:19])
    except ValueError:
        return None
    if network not in NETWORKS or not post_id:
        return None
    audience = p.get("audience") if p.get("audience") in AUDIENCES else None
    n = lambda k: int(p.get(k) or 0)
    return (network, post_id, p.get("url"), published, p.get("format"), audience, p.get("rubric"), p.get("text"),
            n("views"), n("reach"), n("likes"), n("comments"), n("shares"), n("saves"), n("siteClicks"), now)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    name, posts = latest_stats()
    if not name:
        print("У smm/stats немає файлів статистики")
        return
    now = datetime.utcnow().replace(microsecond=0)
    rows = [r for r in (to_row(p, now) for p in posts) if r]
    print(f"{name}: постів у файлі {len(posts)}, до запису {len(rows)}")
    if args.dry_run:
        for r in rows:
            print(f"  {r[0]:9} {r[3]:%d.%m} перегляди {r[8]:>4} охоплення {r[9]:>4} лайки {r[10]:>3}  {r[6] or ''}")
        return

    db = get_db()
    cur = db.cursor()
    cur.execute(TABLE_SQL)
    cur.executemany(UPSERT_SQL, rows)
    db.commit()
    cur.close()
    db.close()
    print(f"Записано в SocialPosts: {len(rows)}")


if __name__ == "__main__":
    main()
