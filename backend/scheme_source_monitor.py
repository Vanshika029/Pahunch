from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
import hashlib
import ipaddress
import json
import logging
import re
import socket
import threading
import unicodedata
from urllib.parse import urlsplit

import httpx

from backend import main


LOGGER = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 1_000_000
SOURCE_TIMEOUT_SECONDS = 10
APPROVED_SOURCE_ROOTS = (
    "gov.in",
    "nic.in",
    "maandhan.in",
    "mudra.org.in",
)
_check_lock = threading.Lock()


class SourceCheckBusy(Exception):
    pass


@dataclass(frozen=True)
class FetchResult:
    content_hash: str | None
    http_status: int | None
    error: str


class _VisibleTextParser(HTMLParser):
    _ignored_tags = {"head", "script", "style", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignored_depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._ignored_tags:
            self._ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._ignored_tags and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.parts.append(data)


def _validate_source_url(
    source_url: str,
    approved_roots: tuple[str, ...] = APPROVED_SOURCE_ROOTS,
) -> str:
    try:
        parsed = urlsplit(source_url)
        hostname = (parsed.hostname or "").rstrip(".").lower()
        port = parsed.port
    except ValueError as error:
        raise ValueError("Invalid source URL") from error

    approved_host = any(hostname == root or hostname.endswith(f".{root}") for root in approved_roots)
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username
        or parsed.password
        or (port is not None and port != 443)
        or not approved_host
    ):
        raise ValueError("Source host is not approved for automatic checks")

    try:
        resolved_addresses = {
            ipaddress.ip_address(result[4][0])
            for result in socket.getaddrinfo(hostname, port or 443, type=socket.SOCK_STREAM)
        }
    except OSError as error:
        raise ValueError("Source host could not be resolved") from error
    if not resolved_addresses or any(not address.is_global for address in resolved_addresses):
        raise ValueError("Source host resolved to a non-public address")
    return hostname


def validate_official_feed_url(feed_url: str) -> str:
    return _validate_source_url(feed_url, ("gov.in", "nic.in"))


def _fetch_source(source_url: str) -> FetchResult:
    try:
        hostname = _validate_source_url(source_url)
    except ValueError as error:
        return FetchResult(None, None, str(error))

    try:
        with httpx.Client(
            timeout=SOURCE_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            headers={
                "Accept": "text/html, application/json, text/plain, application/pdf",
                "User-Agent": "PahunchSchemeSourceMonitor/1.0",
            },
        ) as client:
            with client.stream("GET", source_url) as response:
                status = response.status_code
                if not 200 <= status < 300:
                    return FetchResult(None, status, f"Source returned HTTP {status}")
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                if not (
                    content_type.startswith("text/")
                    or content_type in {"application/json", "application/pdf"}
                ):
                    return FetchResult(None, status, "Source returned an unsupported content type")
                body = bytearray()
                for chunk in response.iter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE_BYTES:
                        return FetchResult(None, status, "Source response exceeded the 1 MB limit")
    except httpx.TimeoutException:
        return FetchResult(None, None, "Source request timed out")
    except httpx.HTTPError as error:
        LOGGER.warning("Source request failed for %s: %s", hostname, type(error).__name__)
        return FetchResult(None, None, f"Source request failed ({type(error).__name__})")

    if not body:
        return FetchResult(None, status, "Source returned an empty response")
    if content_type.startswith("text/") or content_type == "application/json":
        text = bytes(body).decode("utf-8", errors="replace")
        if "html" in content_type:
            parser = _VisibleTextParser()
            parser.feed(text)
            text = " ".join(parser.parts)
        normalized = unicodedata.normalize("NFKC", text)
        canonical_content = re.sub(r"\s+", " ", normalized).strip().encode("utf-8")
    else:
        canonical_content = bytes(body)
    return FetchResult(hashlib.sha256(canonical_content).hexdigest(), status, "")


def _record_result(scheme: dict, result: FetchResult, checked_at: str) -> dict:
    with main.connect_db() as db:
        existing = db.execute(
            "SELECT content_hash, changed_at FROM scheme_source_checks WHERE scheme_id = ?",
            (scheme["id"],),
        ).fetchone()
        content_hash = result.content_hash or (existing["content_hash"] if existing else "")
        changed_at = existing["changed_at"] if existing else ""
        if result.content_hash and existing and existing["content_hash"] and result.content_hash != existing["content_hash"]:
            changed_at = checked_at

        if existing:
            db.execute(
                """UPDATE scheme_source_checks
                SET content_hash = ?, last_checked_at = ?, http_status = ?, last_error = ?, changed_at = ?
                WHERE scheme_id = ?""",
                (content_hash, checked_at, result.http_status, result.error, changed_at, scheme["id"]),
            )
        else:
            db.execute(
                """INSERT INTO scheme_source_checks
                (scheme_id, content_hash, last_checked_at, http_status, last_error, changed_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (scheme["id"], content_hash, checked_at, result.http_status, result.error, changed_at),
            )

    return {
        "scheme_id": scheme["id"],
        "name": scheme["name"],
        "source_url": scheme["source_url"],
        "last_checked_at": checked_at,
        "http_status": result.http_status,
        "last_error": result.error,
        "changed_at": changed_at,
        "changed": bool(changed_at),
    }


def get_source_checks() -> dict:
    with main.connect_db() as db:
        records = db.execute(
            """SELECT s.id AS scheme_id, s.name, s.source_url, c.last_checked_at,
            c.http_status, c.last_error, c.changed_at
            FROM schemes s
            LEFT JOIN scheme_source_checks c ON c.scheme_id = s.id
            WHERE s.status <> 'inactive' AND s.source_url <> ''
            ORDER BY CASE WHEN c.changed_at IS NOT NULL AND c.changed_at <> '' THEN 0
                          WHEN c.last_error IS NOT NULL AND c.last_error <> '' THEN 1
                          ELSE 2 END,
                     s.name"""
        ).fetchall()
    items = [
        {
            **dict(record),
            "changed": bool(record["changed_at"]),
        }
        for record in records
    ]
    return {"items": items, "total": len(items)}


def check_sources() -> dict:
    if not _check_lock.acquire(blocking=False):
        raise SourceCheckBusy("A scheme source check is already running")
    try:
        with main.connect_db() as db:
            schemes = [
                dict(record)
                for record in db.execute(
                    """SELECT id, name, source_url FROM schemes
                    WHERE status <> 'inactive' AND source_url <> ''
                    ORDER BY id LIMIT 100"""
                ).fetchall()
            ]

        unique_urls = list(dict.fromkeys(scheme["source_url"] for scheme in schemes))
        with ThreadPoolExecutor(max_workers=4) as executor:
            fetched = list(executor.map(_fetch_source, unique_urls))
        results_by_url = dict(zip(unique_urls, fetched))
        checked_at = datetime.now(timezone.utc).isoformat()
        items = [
            _record_result(scheme, results_by_url[scheme["source_url"]], checked_at)
            for scheme in schemes
        ]
        errors = sum(bool(item["last_error"]) for item in items)
        changed = sum(item["changed"] for item in items)
        LOGGER.info(
            "Checked %d official scheme sources; %d changed, %d errors",
            len(items),
            changed,
            errors,
        )
        return {
            "checked": len(items),
            "changed": changed,
            "errors": errors,
            "checked_at": checked_at,
            "items": items,
        }
    finally:
        _check_lock.release()


def main_cli() -> int:
    main.initialize_database()
    result = check_sources()
    summary = {
        key: result[key]
        for key in ("checked", "changed", "errors", "checked_at")
    }
    summary["failed_sources"] = [
        {"scheme_id": item["scheme_id"], "name": item["name"], "error": item["last_error"]}
        for item in result["items"]
        if item["last_error"]
    ]
    print(json.dumps(summary, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main_cli())
