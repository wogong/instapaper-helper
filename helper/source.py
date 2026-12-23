import ipaddress
import socket
from datetime import datetime, timezone, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
import nh3
import resvg_py
import trafilatura
import wechat_article_parser as wechat
from bs4 import BeautifulSoup
from PIL import Image


# Some sites reject the default python-httpx User-Agent with 403.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


class Removed(Exception):
    pass


def verified_text(text):
    return not any(
        s in text[:500]
        for s in ("当前环境异常", "完成验证后即可继续访问", "访问过于频繁")
    )


def check_url(url):
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username:
        raise ValueError("invalid_url")
    for record in socket.getaddrinfo(parts.hostname, parts.port or 443):
        if not ipaddress.ip_address(record[4][0]).is_global:
            raise ValueError("private_address")


def download(url, referer=None):
    headers = {"User-Agent": USER_AGENT}
    if referer:
        headers["Referer"] = referer
    for _ in range(8):
        check_url(url)
        response = httpx.get(url, headers=headers, timeout=30)
        if response.has_redirect_location:
            url = urljoin(str(response.url), response.headers["location"])
            continue
        return response.raise_for_status()
    raise ValueError("redirect_limit")


def date(timestamp):
    if timestamp:
        return (
            datetime.fromtimestamp(timestamp, timezone(timedelta(hours=8)))
            .date()
            .isoformat()
        )
    return ""


def extract(bookmark):
    url = bookmark["url"]
    host = urlsplit(url).hostname
    title = bookmark.get("title") or host
    author = bookmark.get("author") or ""
    published = date(bookmark.get("pubtime"))
    if host == "mp.weixin.qq.com":
        result = wechat.parse(url, include_raw_html=True)
        document = BeautifulSoup(result.raw_html, "html.parser")
        root = document.select_one("#js_content")
        if not root:
            if "内容已被删除" in document.get_text():
                raise Removed()
            raise ValueError("missing_wechat_body")
        title = result.article_title or title
        host = result.mp_name or host
        byline = document.select_one("#js_author_name")
        author = (byline.get_text(strip=True) if byline else "") or author
        published = date(result.article_publish_time) or published
    else:
        response = download(url)
        url = str(response.url)
        document = BeautifulSoup(response.content, "lxml")
        meta = trafilatura.extract_metadata(str(document))
        if meta:
            title = meta.title or title
            author = meta.author or author
            published = meta.date or published
        # trafilatura may append text next to the byline, such as an issue number.
        for link in document.select('a[href*="/author"]'):
            name = " ".join(link.get_text().split())
            if name and author.startswith(name + " "):
                author = name
        root = max(
            document.find_all("article"),
            key=lambda tag: len(tag.get_text(strip=True)),
            default=None,
        )
        if root is None:
            root = document.find("main")
        if not root:
            html = trafilatura.extract(
                str(document),
                url=url,
                output_format="html",
                include_images=True,
                include_links=True,
                include_formatting=True,
                include_comments=False,
            )
            root = BeautifulSoup(html or "", "html.parser")
    for node in root.select(
        "script, style, form, iframe, nav, noscript, footer, button"
    ):
        node.decompose()
    for heading in root.select("h1"):
        if " ".join(heading.get_text().split()) == " ".join(title.split()):
            heading.decompose()
    text = root.get_text(strip=True)
    if not text or not verified_text(text):
        raise ValueError("invalid_body")
    for link in root.select("a[href]"):
        link["href"] = urljoin(url, link["href"])
    for image in root.select("img"):
        src = image.get("data-src") or image.get("data-original") or image.get("src")
        if src:
            image["src"] = urljoin(url, src)
        else:
            image.decompose()
    return dict(
        title=title,
        author=author,
        published=published,
        source=host,
        body=nh3.clean("<div>" + root.decode_contents() + "</div>"),
    )


def localize(body, directory: Path, page_url, referer):
    images = {}
    for image in body.select("img"):
        src = image.get("src")
        if not src:
            image.decompose()
            continue
        if src not in images:
            # Image CDNs with hotlink protection require the article as Referer.
            response = download(src, referer)
            data = response.content
            if response.headers.get("content-type", "").startswith("image/svg+xml"):
                data = resvg_py.svg_to_bytes(svg_string=response.text, width=1200, dpi=96)
            with Image.open(BytesIO(data)) as decoded:
                decoded.load()
                extension = decoded.format.lower()
            name = f"{len(images) + 1}.{extension}"
            (directory / name).write_bytes(data)
            images[src] = page_url + name
        image["src"] = images[src]
