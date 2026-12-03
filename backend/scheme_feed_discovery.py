from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import logging
import re
import threading
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import httpx

from backend import main
from backend.scheme_source_monitor import (
    MAX_RESPONSE_BYTES,
    SOURCE_TIMEOUT_SECONDS,
    APPROVED_SOURCE_ROOTS,
    validate_official_feed_url,
)


LOGGER = logging.getLogger(__name__)
MAX_FEEDS = main.SCHEME_DISCOVERY_MAX_FEEDS
MAX_FEED_ITEMS = 100
MAX_CANDIDATES_PER_FEED = 20
_scan_lock = threading.Lock()
_SCHEME_TERMS = re.compile(r"\b(?:scheme|yojana|yojanas)\b|योजना", re.IGNORECASE)


@dataclass(frozen=True)
class FeedItem:
    title: str
    url: str
    summary: str


@dataclass(frozen=True)
class FeedResult:
    feed_id: str
    name: str
    items: tuple[FeedItem, ...]
    error: str


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _text_content(element: ET.Element | None) -> str:
    if element is None:
        return ""
    raw = " ".join(part.strip() for part in element.itertext() if part.strip())
    parser = _TextParser()
    parser.feed(raw)
    return re.sub(r"\s+", " ", " ".join(parser.parts)).strip()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(element: ET.Element, *names: str) -> str:
    for child in element:
        if _local_name(child.tag) in names:
            value = _text_content(child)
            if value:
                return value
    return ""


def _entry_link(entry: ET.Element, feed_url: str) -> str:
    links = [child for child in entry if _local_name(child.tag) == "link"]
    links.sort(key=lambda child: child.attrib.get("rel", "alternate") != "alternate")
    for child in links:
        link = child.attrib.get("href") or _text_content(child)
        if link:
            return urljoin(feed_url, link.strip())
    return ""


def _validate_entry_url(item_url: str) -> str | None:
    try:
        parsed = urlsplit(item_url)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username
        or parsed.password
        or (port is not None and port != 443)
        or not any(hostname == root or hostname.endswith(f".{root}") for root in APPROVED_SOURCE_ROOTS)
    ):
        return None
    return urlunsplit(("https", parsed.netloc.lower(), parsed.path or "/", parsed.query, ""))


def _parse_feed(feed_id: str, name: str, feed_url: str, body: bytes) -> FeedResult:
    if re.search(rb"<!\s*(?:DOCTYPE|ENTITY)\b", body, re.IGNORECASE):
        return FeedResult(feed_id, name, (), "Feed contains a forbidden XML declaration")
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return FeedResult(feed_id, name, (), "Feed is not valid XML")

    entries = [element for element in root.iter() if _local_name(element.tag) in {"item", "entry"}]
    candidates: list[FeedItem] = []
    for entry in entries[:MAX_FEED_ITEMS]:
        title = _child_text(entry, "title")
        if not title or not _SCHEME_TERMS.search(title):
            continue
        item_url = _validate_entry_url(_entry_link(entry, feed_url))
        if not item_url:
            continue
        summary = _child_text(entry, "description", "summary", "content", "encoded")
        if len(summary) < 10:
            summary = (
                f"Official announcement: {title}. Verify scheme eligibility, benefits, dates, "
                "documents, and application details on the official source before publishing."
            )
        candidates.append(FeedItem(title[:160], item_url, summary[:1000]))
        if len(candidates) >= MAX_CANDIDATES_PER_FEED:
            break
    return FeedResult(feed_id, name, tuple(candidates), "")


def _fetch_feed(feed: dict[str, str]) -> FeedResult:
    try:
        hostname = validate_official_feed_url(feed["feed_url"])
    except ValueError as error:
        return FeedResult(feed["id"], feed["name"], (), str(error))
    try:
        with httpx.Client(
            timeout=SOURCE_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            headers={
                "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml",
                "User-Agent": "PahunchOfficialFeedMonitor/1.0",
            },
        ) as client:
            with client.stream("GET", feed["feed_url"]) as response:
                if not 200 <= response.status_code < 300:
                    return FeedResult(
                        feed["id"], feed["name"], (), f"Feed returned HTTP {response.status_code}"
                    )
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if content_type not in {
                    "application/atom+xml",
                    "application/rss+xml",
                    "application/xml",
                    "text/xml",
                    "text/plain",
                }:
                    return FeedResult(
                        feed["id"], feed["name"], (), "Feed returned an unsupported content type"
                    )
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        return FeedResult(feed["id"], feed["name"], (), "Feed exceeded the 1 MB limit")
    except httpx.TimeoutException:
        return FeedResult(feed["id"], feed["name"], (), "Feed request timed out")
    except httpx.HTTPError as error:
        LOGGER.warning("Official feed request failed for %s: %s", hostname, type(error).__name__)
        return FeedResult(
            feed["id"], feed["name"], (), f"Feed request failed ({type(error).__name__})"
        )
    return _parse_feed(feed["id"], feed["name"], feed["feed_url"], bytes(body))


def list_discovery_feeds() -> dict:
    with main.connect_db() as db:
        records = db.execute(
            """SELECT id, name, feed_url, last_checked_at, last_error, created_at
            FROM scheme_discovery_feeds ORDER BY created_at DESC, id"""
        ).fetchall()
    items = [dict(record) for record in records]
    return {"items": items, "total": len(items)}


def add_discovery_feed(name: str, feed_url: str) -> dict:
    validate_official_feed_url(feed_url)
    with main.connect_db() as db:
        count = db.execute(
            "SELECT COUNT(*) AS count FROM scheme_discovery_feeds"
        ).fetchone()["count"]
        if count >= MAX_FEEDS:
            raise ValueError(f"A maximum of {MAX_FEEDS} official feeds can be configured")
        feed_id = hashlib.sha256(feed_url.encode("utf-8")).hexdigest()[:32]
        db.execute(
            """INSERT INTO scheme_discovery_feeds(id, name, feed_url)
            VALUES (?, ?, ?)""",
            (feed_id, name, feed_url),
        )
        record = db.execute(
            """SELECT id, name, feed_url, last_checked_at, last_error, created_at
            FROM scheme_discovery_feeds WHERE id = ?""",
            (feed_id,),
        ).fetchone()
    return dict(record)


def remove_discovery_feed(feed_id: str) -> bool:
    with main.connect_db() as db:
        cursor = db.execute("DELETE FROM scheme_discovery_feeds WHERE id = ?", (feed_id,))
        return cursor.rowcount > 0


def _scheme_candidate(item: FeedItem) -> tuple[str, dict]:
    scheme_id = "feed-" + hashlib.sha256(item.url.encode("utf-8")).hexdigest()[:32]
    payload = main.SchemeInput(
        name=item.title,
        department="Verify department on official source",
        category="Other",
        summary=item.summary,
        benefit="Verify benefit on official source",
        documents=["Verify required documents on official source"],
        source_url=item.url,
        eligibility_notes=(
            "Eligibility criteria were not extracted from the announcement. Verify all current "
            "rules on the official source before publishing."
        ),
        window_notes="Application dates and status are not verified; check the official source.",
    )
    return scheme_id, main.validate_scheme_input(payload)


def scan_discovery_feeds() -> dict:
    if not _scan_lock.acquire(blocking=False):
        raise RuntimeError("An official-feed scan is already running")
    try:
        with main.connect_db() as db:
            feeds = [
                dict(record)
                for record in db.execute(
                    """SELECT id, name, feed_url FROM scheme_discovery_feeds
                    ORDER BY created_at, id LIMIT ?""",
                    (MAX_FEEDS,),
                ).fetchall()
            ]
        with ThreadPoolExecutor(max_workers=3) as executor:
            feed_results = list(executor.map(_fetch_feed, feeds))

        checked_at = datetime.now(timezone.utc).isoformat()
        imported: list[dict] = []
        skipped = 0
        with main.connect_db() as db:
            for result in feed_results:
                db.execute(
                    """UPDATE scheme_discovery_feeds
                    SET last_checked_at = ?, last_error = ? WHERE id = ?""",
                    (checked_at, result.error, result.feed_id),
                )
                for item in result.items:
                    scheme_id, scheme = _scheme_candidate(item)
                    existing = db.execute(
                        "SELECT id FROM schemes WHERE id = ?",
                        (scheme_id,),
                    ).fetchone()
                    if existing:
                        skipped += 1
                        continue
                    main.insert_scheme_record(db, scheme_id, scheme, "official_feed")
                    imported.append({
                        "id": scheme_id,
                        "name": item.title,
                        "source_url": item.url,
                        "status": "draft",
                    })

        errors = sum(bool(result.error) for result in feed_results)
        if imported:
            main._scheme_cache.clear()
        return {
            "feeds_checked": len(feed_results),
            "matched": sum(len(result.items) for result in feed_results),
            "imported": len(imported),
            "skipped": skipped,
            "errors": errors,
            "checked_at": checked_at,
            "items": imported,
            "feed_results": [
                {
                    "feed_id": result.feed_id,
                    "name": result.name,
                    "matched": len(result.items),
                    "error": result.error,
                }
                for result in feed_results
            ],
        }
    finally:
        _scan_lock.release()
