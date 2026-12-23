import argparse
from email.utils import formatdate
import fcntl
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading
import time
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from dotenv import load_dotenv
import httpx
from jinja2 import Environment, PackageLoader

from . import ai, source

DATA = Path("data")
SITE = DATA / "site"
PAGE = Environment(loader=PackageLoader("helper", "."), autoescape=True).get_template(
    "page.html"
)


def site_url():
    return os.environ.get("SITE_URL", "https://savings.wogong.net").rstrip("/")


def page_url(key):
    return f"{site_url()}/{key}/"


def api(path="", payload=None, **params):
    response = httpx.request(
        "GET" if payload is None else "POST",
        "https://www.instapaper.com/api/2/bookmarks" + path,
        headers={"Authorization": "Bearer " + os.environ["INSTAPAPER_ACCESS_TOKEN"]},
        params=params,
        json=payload,
        timeout=45,
    )
    return response.raise_for_status().json()


def initialize(db):
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS sync(started INTEGER, since INTEGER);
    CREATE TABLE IF NOT EXISTS likes(bookmark_id INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS likes_page(published TEXT);
    CREATE TABLE IF NOT EXISTS telegram_sent(article_id INTEGER PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS answers(key TEXT PRIMARY KEY, result TEXT);
    CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY, bookmark TEXT, stage TEXT DEFAULT 'fetch',
        info TEXT, replacement INTEGER, broken INTEGER, error TEXT,
        failures INTEGER DEFAULT 0, retry_at INTEGER DEFAULT 0);
    CREATE VIEW IF NOT EXISTS liked_articles AS
        SELECT id,info FROM jobs WHERE info IS NOT NULL AND
        (id IN (SELECT bookmark_id FROM likes) OR replacement IN (SELECT bookmark_id FROM likes));
    """)


def collect(db):
    now = int(time.time())
    if not db.execute("SELECT 1 FROM likes_page").fetchone():
        with db:
            offset = 0
            while True:
                page = api(section="liked", offset=offset, limit=500)
                items = page["bookmarks"]
                db.executemany(
                    "INSERT OR IGNORE INTO likes VALUES (?)",
                    [(item["id"],) for item in items],
                )
                offset += len(items)
                if not items or offset >= page["total"]:
                    break
            db.execute("INSERT INTO likes_page VALUES (NULL)")
            db.execute(
                "INSERT OR IGNORE INTO telegram_sent SELECT id FROM liked_articles"
            )
    cursor = db.execute("SELECT started,since FROM sync").fetchone()
    if not cursor:
        api(limit=1)
        with db:
            db.execute("INSERT INTO sync VALUES (?,?)", (now, now - 1))
        logging.info("同步起点已保存，等待新收藏")
        return
    started, since = cursor
    offset = 0
    with db:
        while True:
            page = api(since=since, offset=offset, limit=500)
            deleted = page.get("deleted_ids", [])
            for item in page["bookmarks"]:
                if item.get("liked"):
                    db.execute("INSERT OR IGNORE INTO likes VALUES (?)", (item["id"],))
                elif "liked" in item:
                    db.execute("DELETE FROM likes WHERE bookmark_id=?", (item["id"],))
                url = urlsplit(item.get("url") or "")
                if url.hostname == urlsplit(site_url()).hostname:
                    key = url.path.strip("/")
                    if key.isdecimal():
                        db.execute(
                            "UPDATE jobs SET replacement=? WHERE id=? AND stage='posting'",
                            (item["id"], key),
                        )
                    continue
                if (
                    item["time"] <= started
                    or item.get("private_source")
                    or url.scheme not in ("https", "http")
                    or item.get("category") in (1, 2, 3, 5, 6)
                ):
                    continue
                added = db.execute(
                    "INSERT OR IGNORE INTO jobs(id,bookmark) VALUES (?,?)",
                    (item["id"], json.dumps(item)),
                )
                if added.rowcount:
                    logging.info("新收藏 %d 已入队", item["id"])
            for key in deleted:
                db.execute("DELETE FROM likes WHERE bookmark_id=?", (key,))
                db.execute(
                    "UPDATE jobs SET stage='deleted' WHERE id=? AND stage!='done'",
                    (key,),
                )
            count = len(page["bookmarks"]) + len(deleted)
            offset += count
            if count < 500:
                break
        db.execute("UPDATE sync SET since=?", (now - 1,))


def advance(db, key, stage, **fields):
    fields.update(stage=stage, error=None, failures=0, retry_at=0)
    assignments = ",".join(f"{column}=?" for column in fields)
    with db:
        db.execute(
            f"UPDATE jobs SET {assignments} WHERE id=? AND stage!='deleted'",
            (*fields.values(), key),
        )


def prepare(db, job):
    key = job["id"]
    bookmark = json.loads(job["bookmark"])
    article = source.extract(bookmark)
    body = BeautifulSoup(article.pop("body"), "html.parser")
    directory = DATA / f"build-{key}"
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir()
    source.localize(body, directory, page_url(key), bookmark["url"])
    info = ai.process(db, body, article["title"])
    info.update(
        article, id=key, url=bookmark["url"], saved=source.date(bookmark["time"])
    )
    html = PAGE.render(**info, body=str(body), contact=os.environ["CONTACT_EMAIL"])
    (directory / "index.html").write_text(html)
    target = SITE / str(key)
    if target.exists():
        shutil.rmtree(target)
    directory.rename(target)
    advance(db, key, "ready", info=json.dumps(info))


def write_rss(entries):
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Savings"
    ET.SubElement(channel, "link").text = site_url() + "/"
    ET.SubElement(channel, "description").text = "收藏文章与中文摘要"
    ET.SubElement(channel, "language").text = "zh-CN"
    for entry in entries:
        item = ET.SubElement(channel, "item")
        url = page_url(entry["id"])
        ET.SubElement(item, "title").text = entry["title_zh"]
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid").text = url
        ET.SubElement(item, "description").text = entry["summary"]
        ET.SubElement(item, "pubDate").text = formatdate(entry["saved_at"], usegmt=True)
    ET.ElementTree(rss).write(SITE / "rss.xml", encoding="utf-8", xml_declaration=True)


def liked_ids(db):
    return [row[0] for row in db.execute("SELECT id FROM liked_articles ORDER BY id")]


def publish(db, key=None):
    entries = [
        dict(json.loads(info), saved_at=saved_at)
        for info, saved_at in db.execute(
            "SELECT info, json_extract(bookmark,'$.time') AS saved_at FROM jobs "
            "WHERE info IS NOT NULL ORDER BY saved_at DESC,id DESC"
        )
    ]
    (SITE / "index.html").write_text(PAGE.render(entries=entries))
    liked = liked_ids(db)
    directory = SITE / "likes"
    directory.mkdir(exist_ok=True)
    (directory / "index.html").write_text(
        PAGE.render(
            entries=[entry for entry in entries if entry["id"] in liked],
            likes=True,
            title_zh="Likes",
        )
    )
    write_rss(entries)
    subprocess.run(
        [
            "node_modules/.bin/pagefind",
            "--site",
            str(SITE),
            "--root-selector",
            "article",
            "--exclude-selectors",
            "footer",
        ],
        check=True,
        timeout=600,
    )
    subprocess.run(
        [
            "node_modules/.bin/wrangler",
            "pages",
            "deploy",
            str(SITE),
            "--project-name",
            os.getenv("PAGES_PROJECT", "savings"),
            "--branch",
            "main",
        ],
        check=True,
        timeout=600,
    )
    with db:
        if not telegram_enabled():
            db.executemany(
                "INSERT OR IGNORE INTO telegram_sent VALUES (?)", [(i,) for i in liked]
            )
        db.execute("UPDATE likes_page SET published=?", (json.dumps(liked),))
    if key is not None:
        advance(db, key, "published")


def telegram_enabled():
    return os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHANNEL_ID")


def sync_likes(db):
    published = db.execute("SELECT published FROM likes_page").fetchone()[0]
    liked = liked_ids(db)
    if published != json.dumps(liked):
        if db.execute("SELECT 1 FROM jobs WHERE stage='ready'").fetchone():
            return
        if (
            published is None
            and not db.execute("SELECT 1 FROM jobs WHERE info IS NOT NULL").fetchone()
        ):
            return
        publish(db)
    if not telegram_enabled():
        return
    pending = db.execute(
        """SELECT id,info FROM liked_articles WHERE id NOT IN (SELECT article_id FROM telegram_sent)
        AND id IN (SELECT value FROM json_each((SELECT published FROM likes_page))) ORDER BY id"""
    ).fetchall()
    for key, data in pending:
        info = json.loads(data)
        url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage"
        message = f"{info['title_zh']}\n\n{info['summary']}\n\n{page_url(key)}"
        try:
            response = httpx.post(
                url,
                json={
                    "chat_id": os.environ["TELEGRAM_CHANNEL_ID"],
                    "text": message,
                },
                timeout=30,
            )
            response.raise_for_status()
            if not response.json()["ok"]:
                raise ValueError("telegram_failed")
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            logging.warning(
                "书签 %d Telegram 推送失败，稍后重试 %s", key, type(exc).__name__
            )
            return
        with db:
            db.execute("INSERT INTO telegram_sent VALUES (?)", (key,))


def parsed(key):
    try:
        result = api(f"/{key}/parse")["content"]
    except httpx.HTTPStatusError as exc:
        if (
            exc.response.status_code == 400
            and "parsed content unavailable" in exc.response.text.lower()
        ):
            return BeautifulSoup("", "html.parser")
        raise
    return BeautifulSoup(result["body"] or "", "html.parser")


def compact(node):
    # Cloudflare replaces visible email addresses with an encoded placeholder.
    for email in node.select("[data-cfemail]"):
        encoded = bytes.fromhex(email["data-cfemail"])
        email.string = bytes(byte ^ encoded[0] for byte in encoded[1:]).decode()
    return "".join(node.get_text().split())


class ReplacementIncomplete(ValueError):
    pass


def instapaper_content(page):
    # Instapaper may keep only the inner article container and discard its siblings.
    body = page.select_one("#text")
    summary = page.select_one("article > details, article > aside")
    if summary:
        size = len(body.get_text(strip=True))
        for block in body.find_all("div"):
            if len(block.get_text(strip=True)) * 2 > size:
                body = block
        summary.name = "details"
        body.insert(0, summary)
    return str(page.article)


def write_back(db, job):
    key = job["id"]
    stage = job["stage"]
    info = json.loads(job["info"])
    html = (SITE / str(key) / "index.html").read_text()
    page = BeautifulSoup(html, "html.parser")
    if stage == "published":
        remote = httpx.get(page_url(key), timeout=30).raise_for_status()
        remote_text = BeautifulSoup(remote.content.decode(), "html.parser").select_one(
            "#text"
        )
        if not remote_text or compact(remote_text) != compact(page.select_one("#text")):
            raise ValueError("page_pending")
        for image in page.select("img[src]"):
            url = image["src"]
            data = httpx.get(url, timeout=30).raise_for_status().content
            if data != (SITE / str(key) / Path(url).name).read_bytes():
                raise ValueError("image_pending")
        original = parsed(key)
        text = original.get_text(strip=True)
        broken = (not text and not original.img) or not source.verified_text(text)
        api(f"/{key}", {"description": info["summary"]})
        if not broken and not info["bilingual"]:
            advance(db, key, "done")
            return
        advance(db, key, "posting", broken=broken)
        stage = "posting"
    replacement = job["replacement"]
    if stage == "posting":
        if not replacement:
            prefix = "[双语] " if info["bilingual"] else "[全文] "
            saved = api(
                payload=dict(
                    url=page_url(key),
                    title=prefix + info["title_zh"],
                    description=info["summary"],
                    content=instapaper_content(page),
                    canonicalize=False,
                )
            )
            replacement = saved.get("bookmark", saved)["id"]
        advance(db, key, "verify", replacement=replacement)
        stage = "verify"
    if stage == "verify":
        actual = parsed(replacement)
        text = compact(actual)
        summary = "".join(info["summary"].split())
        if not summary or summary not in text[: 512 + len(summary)]:
            raise ReplacementIncomplete(
                f"stage=verify replacement={replacement} 正文开头缺少完整摘要 "
                f"正文字符数={len(text)} 摘要字符数={len(summary)}"
            )
    archive_original = os.getenv("ARCHIVE_ORIGINAL_AFTER_BILINGUAL", "true")
    if info["bilingual"] and archive_original.strip().lower() != "true":
        advance(db, key, "done")
        return
    if stage == "verify":
        advance(db, key, "archive")
    api(f"/{key}/move", {"section": "archive"})
    advance(db, key, "done")


def process_jobs(db):
    SITE.mkdir(parents=True, exist_ok=True)
    pending = db.execute(
        """SELECT id FROM jobs WHERE retry_at<=?
        AND stage NOT IN ('deleted','removed','done')
        ORDER BY stage='fetch', id""",
        (time.time(),),
    ).fetchall()
    for (key,) in pending:
        try:
            job = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if job["stage"] == "fetch":
                prepare(db, job)
                job = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if job["stage"] == "ready":
                publish(db, key)
                job = db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()
            if job["stage"] != "deleted":
                write_back(db, job)
                logging.info("书签 %d 回写完成", key)
        except source.Removed:
            advance(db, key, "removed")
        except Exception as exc:
            reason = type(exc).__name__
            details = ""
            if isinstance(exc, ReplacementIncomplete):
                reason = "replacement_incomplete"
                details = f" {exc}"
            elif isinstance(exc, source.wechat.WeChatVerifyError):
                reason = "verification_required"
            elif isinstance(exc, httpx.HTTPStatusError):
                reason += f" HTTP {exc.response.status_code}"
            elif type(exc) is ValueError and str(exc).isidentifier():
                reason = str(exc)
            logging.warning("书签 %d 处理失败，稍后重试 %s%s", key, reason, details)
            delay = min(86400, 300 * 2 ** min(9, job["failures"]))
            with db:
                db.execute(
                    "UPDATE jobs SET error=?,failures=failures+1,retry_at=? WHERE id=?",
                    (reason, int(time.time()) + delay, key),
                )

    sync_likes(db)


def sync(db):
    initialize(db)
    collect(db)
    process_jobs(db)


def poll(pending):
    db = sqlite3.connect(DATA / "state.db", timeout=60)
    while True:
        try:
            collect(db)
            pending.set()
        except Exception as exc:
            logging.error("收藏同步失败 %s", type(exc).__name__)
        time.sleep(60)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["sync", "run"])
    args = parser.parse_args()
    load_dotenv(Path(".env"))
    required = [
        "INSTAPAPER_ACCESS_TOKEN",
        "OPENAI_API_KEY",
        "SUMMARY_MODEL",
        "TRANSLATION_MODEL",
        "CONTACT_EMAIL",
        "CLOUDFLARE_ACCOUNT_ID",
        "CLOUDFLARE_API_TOKEN",
    ]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        parser.error("缺少配置 " + ", ".join(missing))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    DATA.mkdir(exist_ok=True)
    with (DATA / "sync.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = sqlite3.connect(DATA / "state.db", timeout=60)
        if args.command == "sync":
            sync(db)
            return
        initialize(db)
        pending = threading.Event()
        threading.Thread(target=poll, args=(pending,), daemon=True).start()
        while pending.wait():
            pending.clear()
            try:
                process_jobs(db)
            except Exception as exc:
                logging.error("同步失败 %s", type(exc).__name__)
