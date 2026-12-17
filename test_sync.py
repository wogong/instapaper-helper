import json
import os
import sqlite3
import tempfile
import unittest
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import OpenAI
from helper import main


class SyncTest(unittest.TestCase):
    def test_cloudflare_email_in_published_text(self):
        encoded = (bytes([17]) + bytes(c ^ 17 for c in b"test@example.org")).hex()
        body = main.BeautifulSoup(
            f'<p>联系 <span data-cfemail="{encoded}">[email protected]</span></p>',
            "html.parser",
        )
        self.assertEqual(main.compact(body), "联系test@example.org")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        data = Path(temp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.enterContext(patch.multiple(main, DATA=data, SITE=data / "site"))
        self.enterContext(
            patch.dict(
                os.environ,
                INSTAPAPER_ACCESS_TOKEN="test",
                OPENAI_API_KEY="test",
                SUMMARY_MODEL="summary",
                TRANSLATION_MODEL="translation",
                CONTACT_EMAIL="test@example.org",
                SITE_URL="https://savings.example.org",
            )
        )
        os.environ.pop("ARCHIVE_ORIGINAL_AFTER_BILINGUAL", None)
        self.deploy = self.enterContext(patch("helper.main.subprocess")).run
        self.enterContext(patch("helper.source.check_url"))
        self.enterContext(
            patch.object(httpx.HTTPTransport, "handle_request", side_effect=self.handle)
        )
        self.enterContext(
            patch(
                "helper.ai.OpenAI",
                side_effect=lambda **kwargs: OpenAI(
                    base_url="https://model.example.org/v1",
                    http_client=httpx.Client(
                        transport=httpx.MockTransport(self.handle)
                    ),
                ),
            )
        )
        self.calls = []
        self.saved = {}
        self.archived = []
        self.incomplete = True
        main.sync(self.db)
        self.started = self.db.execute("select started from sync").fetchone()[0]

    def handle(self, request):
        url = request.url
        path = url.path
        payload = json.loads(request.content) if request.content else None
        if path.endswith("/chat/completions"):
            self.assertEqual(request.headers.get("agent"), "instapaper-helper")
            self.calls.append(payload["model"])
            text = payload["messages"][1]["content"]
            if payload["model"] == "translation":
                result = {key: "译文" for key in json.loads(text)}
            else:
                result = dict(
                    language="en" if "English" in text else "zh",
                    title_zh="标题",
                    summary="摘要",
                    key_points=["甲", "乙", "丙"],
                )
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(result),
                            }
                        }
                    ]
                },
            )
        if url.host == "example.org":
            text = {"/1": "中文", "/2": "English", "/3": "修复正文"}[path]
            return httpx.Response(
                200,
                text=f"<article><p>{text}</p><pre><code>foo()</code></pre><script>bad()</script></article>",
            )
        if url.host == "savings.example.org":
            return httpx.Response(
                200, content=(main.SITE / path.strip("/") / "index.html").read_bytes()
            )
        if path.endswith("/bookmarks"):
            if payload:
                key = int(payload["url"].strip("/").split("/")[-1]) + 100
                self.saved[key] = payload
                return httpx.Response(200, json={"id": key})
            if "since" not in url.params:
                return httpx.Response(200, json={"bookmarks": []})
            items = [
                dict(id=i, time=self.started + i, url=f"https://example.org/{i}")
                for i in range(4)
            ]
            items.append(dict(id=77, time=self.started + 1, url=main.page_url(2)))
            return httpx.Response(200, json={"bookmarks": items})
        if path.endswith("/parse"):
            key = int(path.split("/")[-2])
            body = "当前环境异常" if key == 3 else "正常"
            if key in self.saved:
                body = self.saved[key]["content"]
            if key in (102, 103) and self.incomplete:
                body = "不完整"
            return httpx.Response(200, json={"content": {"body": body}})
        if path.endswith("/move"):
            self.archived.append(path)
        return httpx.Response(200, json={})

    def test_new_articles_have_one_backup_with_source_before_body(self):
        self.incomplete = False
        main.sync(self.db)
        main.sync(self.db)
        pages = sorted(main.SITE.glob("*/index.html"))
        self.assertEqual([path.parent.name for path in pages], ["1", "2", "3"])
        for path in pages:
            key = int(path.parent.name)
            documents = [path.read_text()]
            if key in (2, 3):
                self.assertEqual(self.saved[100 + key]["description"], "摘要")
                documents.append(self.saved[100 + key]["content"])
            for html in documents:
                page = main.BeautifulSoup(html, "html.parser")
                details = page.select_one("#text").find_previous_sibling("details")
                self.assertIsNotNone(details)
                self.assertNotIn("open", details.attrs)
                self.assertEqual(details.summary.text, "AI 摘要")
                self.assertEqual(details.p.text, "摘要")
                self.assertEqual(
                    [li.text for li in details.find_all("li")], ["甲", "乙", "丙"]
                )
                link = page.select_one("#text").find_previous_sibling().a
                self.assertEqual(link["href"], f"https://example.org/{key}")
                self.assertEqual(link.text, link["href"])

    def test_rss_matches_homepage(self):
        main.sync(self.db)
        feed = ET.parse(main.SITE / "rss.xml")
        items = feed.findall("channel/item")
        urls = [main.page_url(key) for key in (3, 2, 1)]
        self.assertEqual([item.findtext("guid") for item in items], urls)
        self.assertEqual(items[0].findtext("link"), urls[0])
        self.assertEqual(items[0].findtext("title"), "example.org")
        self.assertEqual(items[1].findtext("title"), "标题")
        self.assertEqual(items[0].findtext("description"), "摘要")
        date = parsedate_to_datetime(items[0].findtext("pubDate"))
        self.assertEqual(date.timestamp(), self.started + 3)
        html = (main.SITE / "index.html").read_text()
        self.assertIn('type="application/rss+xml" title="Savings" href="/rss.xml"', html)

    def test_write_back_before_next_article(self):
        events = []
        prepare, write_back = main.prepare, main.write_back

        def record(handler):
            def wrapped(db, job):
                events.append((handler.__name__, job["id"]))
                handler(db, job)

            return wrapped

        with (
            patch.object(main, "prepare", record(prepare)),
            patch.object(main, "write_back", record(write_back)),
        ):
            main.sync(self.db)
        self.assertEqual(
            events,
            [(step, key) for key in (1, 2, 3) for step in ("prepare", "write_back")],
        )

    def test_index_failure_stops_deployment(self):
        self.deploy.side_effect = RuntimeError("index failed")
        main.sync(self.db)
        self.assertEqual(
            [call.args[0][0] for call in self.deploy.call_args_list],
            ["node_modules/.bin/pagefind"] * 3,
        )
        ready = self.db.execute("SELECT count(*) FROM jobs WHERE stage='ready'")
        self.assertEqual(ready.fetchone()[0], 3)
        self.assertFalse(self.saved)

    def test_publish_retry_and_archive_only_after_verification(self):
        def offline(command, **kwargs):
            if command[0].endswith("wrangler"):
                raise RuntimeError("offline")

        self.deploy.side_effect = offline
        main.sync(self.db)
        self.assertFalse(self.saved)
        self.deploy.side_effect = None
        self.db.execute("UPDATE jobs SET retry_at=0")
        main.sync(self.db)
        self.assertEqual(set(self.saved), {102, 103})
        self.assertEqual(self.saved[103]["title"], "[全文] example.org")
        html = self.saved[102]["content"]
        self.assertIn("译文", html)
        self.assertIn("<code>foo()</code>", html)
        self.assertNotIn("bad()", html)
        self.assertFalse(self.archived)
        self.incomplete = False
        self.db.execute("UPDATE jobs SET retry_at=0")
        main.sync(self.db)
        main.sync(self.db)
        self.assertEqual(
            self.archived, ["/api/2/bookmarks/2/move", "/api/2/bookmarks/3/move"]
        )
        self.assertEqual(self.calls.count("summary"), 3)
        self.assertEqual(self.calls.count("translation"), 1)
        self.assertEqual(
            sum(
                call.args[0][0].endswith("wrangler")
                for call in self.deploy.call_args_list
            ),
            6,
        )
        self.assertEqual(
            self.db.execute("select count(*) from jobs where stage='done'").fetchone()[
                0
            ],
            3,
        )

    def test_keep_original_after_bilingual(self):
        os.environ["ARCHIVE_ORIGINAL_AFTER_BILINGUAL"] = "false"
        self.incomplete = False
        main.sync(self.db)
        self.assertIn(102, self.saved)
        self.assertEqual(self.archived, ["/api/2/bookmarks/3/move"])
        self.assertEqual(
            self.db.execute("SELECT stage FROM jobs WHERE id=2").fetchone()[0], "done"
        )

    def test_parsed_content_unavailable_differs_from_rate_limit(self):
        with patch.object(
            httpx.HTTPTransport,
            "handle_request",
            return_value=httpx.Response(
                400, json={"error": "Parsed content unavailable"}
            ),
        ):
            self.assertFalse(main.parsed(4).get_text())
        with patch.object(
            httpx.HTTPTransport, "handle_request", return_value=httpx.Response(429)
        ):
            with self.assertRaises(httpx.HTTPStatusError):
                main.parsed(4)

    def test_timeout_after_saving_resumes_from_sync_feed(self):
        self.incomplete = False
        original = main.api

        def lost_response(path="", payload=None, **params):
            response = original(path, payload, **params)
            if payload and payload.get("url") == main.page_url(2):
                raise httpx.ReadTimeout("timeout")
            if 102 in self.saved and "since" in params:
                response["bookmarks"].append(dict(id=102, url=main.page_url(2)))
            return response

        with patch.object(main, "api", side_effect=lost_response):
            main.sync(self.db)
            self.db.execute("UPDATE jobs SET retry_at=0")
            main.sync(self.db)
        self.assertEqual(
            self.db.execute("SELECT stage FROM jobs WHERE id=2").fetchone()[0], "done"
        )

    def test_blocked_source(self):
        with patch.object(
            main.source, "extract", side_effect=main.source.wechat.WeChatVerifyError()
        ):
            main.sync(self.db)
        self.assertFalse(self.calls)
        self.assertFalse(self.saved)
        self.assertEqual(
            self.db.execute(
                "SELECT count(*) FROM jobs WHERE error='verification_required'"
            ).fetchone()[0],
            3,
        )
