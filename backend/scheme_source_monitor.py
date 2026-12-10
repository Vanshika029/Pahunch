from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import unicodedata
import uuid
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx

from backend import main


LOGGER = logging.getLogger(__name__)
MAX_RESPONSE_BYTES = 1_000_000
SOURCE_TIMEOUT_SECONDS = 10
MAX_DOCUMENTS_PER_SOURCE = 12
HOST_MIN_INTERVAL_SECONDS = 1.0
MAX_RETRIES = 2
RETRY_DELAY_SECONDS = 1.0
MAX_REDIRECTS = 5
REDIRECT_STATUS_CODES = {301, 302, 303, 307, 308}
PAHUNCH_USER_AGENT = "PahunchSchemeSourceMonitor/1.0"
APPROVED_SOURCE_ROOTS = (
    "gov.in",
    "nic.in",
    "maandhan.in",
    "mudra.org.in",
)
_check_lock = threading.Lock()
_host_request_times: dict[str, float] = {}
_host_request_lock = threading.Lock()
_robots_cache: dict[str, tuple[float, RobotFileParser | None]] = {}
_robots_cache_lock = threading.Lock()


class SourceCheckBusy(Exception):
    pass


class DuplicateSourceError(Exception):
    pass


@dataclass(frozen=True)
class FetchResult:
    content_hash: str | None
    http_status: int | None
    error: str
    body: bytes = b""
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    retry_after: str = ""
    final_url: str = ""


@dataclass(frozen=True)
class SourceDocument:
    source_url: str
    title: str
    text: str
    error: str = ""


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


class _PageParser(_VisibleTextParser):
    def __init__(self) -> None:
        super().__init__()
        self.title_parts: list[str] = []
        self._in_title = False
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        super().handle_starttag(tag, attrs)
        if tag == "title":
            self._in_title = True
        if tag == "a":
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._in_title:
            self.title_parts.append(data)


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
        (hostname == "myscheme.gov.in" or hostname.endswith(".myscheme.gov.in"))
        and os.getenv("PAHUNCH_MYSCHEME_AUTHORIZED", "").strip().lower() != "true"
    ):
        raise ValueError("myScheme automated access requires written authorization")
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


def _pace_host(hostname: str) -> None:
    with _host_request_lock:
        now = time.monotonic()
        next_allowed_at = _host_request_times.get(hostname, now)
        wait = max(0.0, next_allowed_at - now)
        _host_request_times[hostname] = max(now, next_allowed_at) + HOST_MIN_INTERVAL_SECONDS
    if wait > 0:
        time.sleep(wait)


def _redirect_target(current_url: str, response: httpx.Response) -> tuple[str | None, str]:
    location = response.headers.get("location", "").strip()
    if not location:
        return None, "Source redirect did not include a destination"
    try:
        target = urljoin(current_url, location)
        parsed = urlsplit(target)
        target = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, parsed.query, ""))
        _validate_source_url(target)
    except ValueError as error:
        return None, f"Source redirect rejected: {error}"
    return target, ""


def _robots_allowed(source_url: str, hostname: str) -> tuple[bool, str]:
    now = time.monotonic()
    with _robots_cache_lock:
        cached = _robots_cache.get(hostname)
        if cached and cached[0] > now:
            rules = cached[1]
            return (rules is None or rules.can_fetch(PAHUNCH_USER_AGENT, source_url), "")

    parsed = urlsplit(source_url)
    robots_url = urlunsplit(("https", parsed.netloc, "/robots.txt", "", ""))
    try:
        with httpx.Client(
            timeout=SOURCE_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
            headers={"User-Agent": PAHUNCH_USER_AGENT, "Accept": "text/plain"},
        ) as client:
            current_url = robots_url
            for redirect_count in range(MAX_REDIRECTS + 1):
                current_hostname = _validate_source_url(current_url)
                _pace_host(current_hostname)
                response = client.get(current_url)
                if response.status_code not in REDIRECT_STATUS_CODES:
                    break
                if redirect_count == MAX_REDIRECTS:
                    return False, "robots.txt exceeded the redirect limit; scan skipped"
                redirect_url, redirect_error = _redirect_target(current_url, response)
                if redirect_error or not redirect_url:
                    return False, f"Could not retrieve robots.txt ({redirect_error})"
                current_url = redirect_url
    except httpx.HTTPError as error:
        return False, f"Could not retrieve robots.txt ({type(error).__name__})"
    except ValueError as error:
        return False, f"Could not validate robots.txt URL: {error}"

    if response.status_code in {404, 410}:
        rules = None
    elif not 200 <= response.status_code < 300:
        return False, f"robots.txt returned HTTP {response.status_code}; scan skipped"
    else:
        if len(response.content) > 256_000:
            return False, "robots.txt exceeded the 256 KB limit; scan skipped"
        if response.content:
            rules = RobotFileParser()
            rules.set_url(robots_url)
            rules.parse(response.text.splitlines())
        else:
            rules = None
    with _robots_cache_lock:
        _robots_cache[hostname] = (now + 6 * 60 * 60, rules)
    if rules is not None and not rules.can_fetch(PAHUNCH_USER_AGENT, source_url):
        return False, "robots.txt disallows this source URL"
    return True, ""


def _retry_after_timestamp(value: str) -> str:
    value = value.strip()
    if value.isdigit():
        return datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() + int(value),
            tz=timezone.utc,
        ).isoformat()
    try:
        from email.utils import parsedate_to_datetime

        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return ""


def _download_source(
    source_url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    check_robots: bool = True,
) -> FetchResult:
    try:
        hostname = _validate_source_url(source_url)
    except ValueError as error:
        return FetchResult(None, None, str(error))
    if check_robots:
        allowed, error = _robots_allowed(source_url, hostname)
        if not allowed:
            return FetchResult(None, None, error)

    headers = {
        "Accept": "text/html, application/json, text/plain, application/pdf, "
        "application/atom+xml, application/rss+xml, application/xml, text/xml",
        "User-Agent": PAHUNCH_USER_AGENT,
    }
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified
    last_error = "Source request failed"
    for attempt in range(MAX_RETRIES):
        should_retry = False
        try:
            with httpx.Client(
                timeout=SOURCE_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
                headers=headers,
            ) as client:
                current_url = source_url
                for redirect_count in range(MAX_REDIRECTS + 1):
                    current_hostname = _validate_source_url(current_url)
                    if check_robots and current_url != source_url:
                        allowed, error = _robots_allowed(current_url, current_hostname)
                        if not allowed:
                            return FetchResult(None, None, error)
                    _pace_host(current_hostname)
                    redirect_url = None
                    with client.stream("GET", current_url) as response:
                        status = response.status_code
                        if status in REDIRECT_STATUS_CODES:
                            if redirect_count == MAX_REDIRECTS:
                                return FetchResult(
                                    None, status, "Source exceeded the redirect limit"
                                )
                            redirect_url, redirect_error = _redirect_target(
                                current_url, response
                            )
                            if redirect_error or not redirect_url:
                                return FetchResult(None, status, redirect_error)
                        elif status == 304:
                            return FetchResult(
                                None,
                                status,
                                "",
                                etag=etag,
                                last_modified=last_modified,
                                final_url=current_url,
                            )
                        elif status == 429:
                            retry_after = _retry_after_timestamp(
                                response.headers.get("retry-after", "")
                            )
                            return FetchResult(
                                None,
                                status,
                                "Source rate limited the scan; retry scheduled.",
                                retry_after=str(retry_after) if retry_after else "",
                                final_url=current_url,
                            )
                        elif status >= 500 and attempt + 1 < MAX_RETRIES:
                            time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))
                            should_retry = True
                        elif not 200 <= status < 300:
                            return FetchResult(
                                None, status, f"Source returned HTTP {status}",
                                final_url=current_url,
                            )
                        else:
                            content_type = response.headers.get(
                                "content-type", ""
                            ).split(";", 1)[0].lower()
                            if not (
                                content_type.startswith("text/")
                                or content_type in {
                                    "application/json",
                                    "application/pdf",
                                    "application/atom+xml",
                                    "application/rss+xml",
                                    "application/xml",
                                    "application/xhtml+xml",
                                }
                            ):
                                return FetchResult(
                                    None,
                                    status,
                                    "Source returned an unsupported content type",
                                    final_url=current_url,
                                )
                            body = bytearray()
                            for chunk in response.iter_bytes():
                                body.extend(chunk)
                                if len(body) > MAX_RESPONSE_BYTES:
                                    return FetchResult(
                                        None,
                                        status,
                                        "Source response exceeded the 1 MB limit",
                                        final_url=current_url,
                                    )
                            return FetchResult(
                                hashlib.sha256(body).hexdigest(),
                                status,
                                "",
                                bytes(body),
                                content_type,
                                response.headers.get("etag", ""),
                                response.headers.get("last-modified", ""),
                                final_url=current_url,
                            )
                    if redirect_url:
                        current_url = redirect_url
                        continue
                    if should_retry:
                        break
        except httpx.TimeoutException:
            last_error = "Source request timed out"
        except ValueError as error:
            return FetchResult(None, None, f"Source redirect rejected: {error}")
        except httpx.HTTPError as error:
            LOGGER.warning(
                "Source request failed for %s: %s", hostname, type(error).__name__
            )
            last_error = f"Source request failed ({type(error).__name__})"
        if attempt + 1 < MAX_RETRIES:
            time.sleep(RETRY_DELAY_SECONDS * (attempt + 1))
    return FetchResult(None, None, last_error)


def source_id_for_url(source_url: str) -> str:
    normalized = source_url.strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


def get_registered_sources() -> dict:
    with main.connect_db() as db:
        records = db.execute(
            """SELECT id, name, source_url, government_level, region_code, state, district,
            department, source_type, monitoring_interval_hours, active, reliability_status,
            last_checked_at, last_successful_scan, last_discovered_update, last_error,
            etag, last_modified, retry_after, created_at, updated_at
            FROM scheme_sources WHERE active = 1 ORDER BY name"""
        ).fetchall()
    items = [dict(record) for record in records]
    for item in items:
        item["active"] = bool(item["active"])
    return {"items": items, "total": len(items)}


def add_registered_source(source: dict) -> dict:
    source_url = source["source_url"].strip()
    with main.connect_db() as db:
        if db.execute(
            "SELECT id FROM scheme_sources WHERE source_url = ?",
            (source_url,),
        ).fetchone():
            raise DuplicateSourceError("This source URL is already registered")
    _validate_source_url(source_url)
    source_id = source_id_for_url(source_url)
    region_code = source["region_code"].strip()
    state = source["state"].strip()
    if state:
        region_code = next(
            (
                code for code, name, _ in main.SCHEME_REGIONS
                if name.casefold() == state.casefold()
            ),
            region_code,
        )
    with main.connect_db() as db:
        db.execute(
            """INSERT INTO scheme_sources
            (id, name, source_url, government_level, region_code, state, district,
             department, source_type, monitoring_interval_hours, active, reliability_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'unverified')""",
            (
                source_id,
                source["name"].strip(),
                source_url,
                source["government_level"],
                region_code,
                state,
                source["district"].strip(),
                source["department"].strip(),
                source["source_type"],
                source["monitoring_interval_hours"],
                int(source["active"]),
            ),
        )
        return dict(db.execute(
            "SELECT * FROM scheme_sources WHERE id = ?",
            (source_id,),
        ).fetchone())


def update_registered_source(source_id: str, source: dict) -> dict | None:
    source_url = source["source_url"].strip()
    region_code = source["region_code"].strip()
    state = source["state"].strip()
    if state:
        region_code = next(
            (
                code for code, name, _ in main.SCHEME_REGIONS
                if name.casefold() == state.casefold()
            ),
            region_code,
        )
    with main.connect_db() as db:
        existing = db.execute(
            "SELECT id, source_url FROM scheme_sources WHERE id = ?",
            (source_id,),
        ).fetchone()
        if not existing:
            return None
        duplicate = db.execute(
            "SELECT id FROM scheme_sources WHERE source_url = ? AND id <> ?",
            (source_url, source_id),
        ).fetchone()
        if duplicate:
            raise DuplicateSourceError("This source URL is already registered")
        if source_url != existing["source_url"]:
            _validate_source_url(source_url)
        db.execute(
            """UPDATE scheme_sources SET name = ?, source_url = ?, government_level = ?,
            region_code = ?, state = ?, district = ?, department = ?, source_type = ?,
            monitoring_interval_hours = ?, active = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?""",
            (
                source["name"].strip(),
                source_url,
                source["government_level"],
                region_code,
                state,
                source["district"].strip(),
                source["department"].strip(),
                source["source_type"],
                source["monitoring_interval_hours"],
                int(source["active"]),
                source_id,
            ),
        )
        return dict(db.execute(
            "SELECT * FROM scheme_sources WHERE id = ?",
            (source_id,),
        ).fetchone())


def deactivate_registered_source(source_id: str) -> bool:
    with main.connect_db() as db:
        cursor = db.execute(
            """UPDATE scheme_sources SET active = 0, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND active = 1""",
            (source_id,),
        )
        return cursor.rowcount > 0


def _fetch_source(source_url: str) -> FetchResult:
    result = _download_source(source_url)
    if result.error or not result.body:
        return result
    content = result.body
    if result.content_type.startswith("text/") or result.content_type == "application/json":
        text = content.decode("utf-8", errors="replace")
        if "html" in result.content_type:
            parser = _VisibleTextParser()
            parser.feed(text)
            text = " ".join(parser.parts)
        normalized = unicodedata.normalize("NFKC", text)
        canonical_content = re.sub(r"\s+", " ", normalized).strip().encode("utf-8")
    else:
        canonical_content = content
    return FetchResult(
        hashlib.sha256(canonical_content).hexdigest(),
        result.http_status,
        "",
        result.body,
        result.content_type,
        result.etag,
        result.last_modified,
        result.retry_after,
        result.final_url,
    )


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
    owner = _claim_job_lock("scheme_source_content_check")
    if not owner:
        _check_lock.release()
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
        _release_job_lock("scheme_source_content_check", owner)
        _check_lock.release()


def _extract_document(source_url: str, result: FetchResult) -> SourceDocument:
    if result.error:
        return SourceDocument(source_url, "", "", result.error)
    if not result.body:
        return SourceDocument(source_url, "", "", "Source returned no document text")

    content_type = result.content_type
    if content_type == "application/pdf":
        try:
            import fitz
        except ImportError:
            return SourceDocument(
                source_url,
                "",
                "",
                "PDF extraction dependency is missing; install pymupdf.",
            )
        try:
            with fitz.open(stream=result.body, filetype="pdf") as document:
                page_text = []
                for page in document[:50]:
                    page_text.append(page.get_text("text"))
                text = "\n".join(page_text)[:40_000]
        except (RuntimeError, ValueError) as error:
            return SourceDocument(
                source_url,
                "",
                "",
                f"PDF could not be read ({type(error).__name__}).",
            )
        if not text.strip():
            return SourceDocument(source_url, "", "", "PDF contains no extractable text")
        return SourceDocument(source_url, "", text)

    decoded = result.body.decode("utf-8", errors="replace")
    if "html" in content_type or content_type == "application/xhtml+xml":
        parser = _PageParser()
        parser.feed(decoded)
        title = re.sub(r"\s+", " ", " ".join(parser.title_parts)).strip()[:300]
        text = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", " ".join(parser.parts))).strip()
        return SourceDocument(source_url, title, text[:40_000])
    return SourceDocument(source_url, "", decoded[:40_000])


def _same_host_urls(base_url: str, candidate_urls: list[str], limit: int) -> list[str]:
    base_host = (urlsplit(base_url).hostname or "").casefold()
    result = []
    seen = {base_url}
    for candidate in candidate_urls:
        absolute = urljoin(base_url, candidate)
        try:
            parsed = urlsplit(absolute)
        except ValueError:
            continue
        if (
            parsed.scheme.lower() != "https"
            or (parsed.hostname or "").casefold() != base_host
            or parsed.username
            or parsed.password
            or (parsed.port is not None and parsed.port != 443)
        ):
            continue
        normalized = urlunsplit(("https", parsed.netloc.lower(), parsed.path or "/", parsed.query, ""))
        if normalized not in seen:
            seen.add(normalized)
            result.append(normalized)
        if len(result) >= limit:
            break
    return result


def _documents_for_registry_source(source: dict, result: FetchResult) -> list[SourceDocument]:
    if result.error:
        return [SourceDocument(source["source_url"], "", "", result.error)]
    source_type = source["source_type"]
    source_url = result.final_url or source["source_url"]
    documents = [_extract_document(source_url, result)]
    if source_type == "sitemap" and result.content_type in {
        "application/xml", "application/atom+xml", "text/xml",
    }:
        import xml.etree.ElementTree as ET

        try:
            root = ET.fromstring(result.body)
            locations = [
                node.text.strip()
                for node in root.iter()
                if node.tag.rsplit("}", 1)[-1].lower() == "loc" and node.text
            ]
        except ET.ParseError:
            return [SourceDocument(source_url, "", "", "Sitemap is not valid XML")]
        candidates = [
            url for url in _same_host_urls(
                source_url, locations, MAX_DOCUMENTS_PER_SOURCE - 1
            )
            if re.search(r"scheme|yojana|benefit|welfare", url, re.IGNORECASE)
        ]
        for url in candidates:
            child_result = _download_source(url)
            documents.append(_extract_document(url, child_result))
        return documents[:MAX_DOCUMENTS_PER_SOURCE]

    if source_type == "webpage" and "html" in result.content_type:
        parser = _PageParser()
        parser.feed(result.body.decode("utf-8", errors="replace"))
        pdf_hrefs = []
        scheme_hrefs = []
        discovery_terms = re.compile(
            r"(scheme|schemes|yojana|yojana|yojna|welfare|benefit|"
            r"scholarship|pension|subsidy|housing|loan|insurance)",
            re.IGNORECASE,
        )
        for href in parser.links:
            try:
                absolute = urljoin(source_url, href)
                if urlsplit(absolute).path.lower().endswith(".pdf"):
                    pdf_hrefs.append(href)
                if discovery_terms.search(absolute):
                    scheme_hrefs.append(href)
            except ValueError:
                continue
        pdf_links = _same_host_urls(
            source_url,
            pdf_hrefs,
            MAX_DOCUMENTS_PER_SOURCE - 1,
        )
        for url in pdf_links:
            pdf_result = _download_source(url)
            documents.append(_extract_document(url, pdf_result))
        remaining = max(0, MAX_DOCUMENTS_PER_SOURCE - len(documents))
        if remaining:
            scheme_links = _same_host_urls(
                source_url,
                scheme_hrefs,
                remaining,
            )
            for url in scheme_links:
                page_result = _download_source(url)
                documents.append(_extract_document(url, page_result))
    return documents[:MAX_DOCUMENTS_PER_SOURCE]


_EXTRACTION_TO_SCHEME_FIELD = {
    "scheme_name": "name",
    "description": "summary",
    "objectives": "objectives",
    "government_level": "government_level",
    "state_ut": "states",
    "applicable_districts": "districts",
    "department": "department",
    "beneficiary_categories": "beneficiary_categories",
    "eligibility_criteria": "eligibility_criteria",
    "minimum_age": "min_age",
    "maximum_age": "max_age",
    "minimum_income": "min_income",
    "maximum_income": "max_income",
    "gender_restrictions": "genders",
    "occupation_restrictions": "occupation_restrictions",
    "benefits": "benefit",
    "required_documents": "documents",
    "application_procedure": "application_procedure",
    "application_url": "source_url",
    "application_start_date": "application_start_date",
    "application_deadline": "application_deadline",
    "scheme_valid_from": "scheme_valid_from",
    "scheme_valid_until": "scheme_valid_until",
    "source_publication_date": "source_publication_date",
}


def _candidate_data_for_extraction(extraction: Any, source: dict) -> tuple[dict, dict]:
    extracted = extraction.data.model_dump(exclude={"evidence"})
    values = {}
    for source_field, scheme_field in _EXTRACTION_TO_SCHEME_FIELD.items():
        value = extracted.get(source_field)
        if value in (None, "", []):
            continue
        if source_field == "application_url":
            try:
                _validate_source_url(value)
            except ValueError:
                extracted[source_field] = None
                continue
        if source_field in {"gender_restrictions"}:
            value = [item.lower() for item in value]
        values[scheme_field] = value
    if values.get("government_level") == "central":
        values.setdefault("region_code", "IN")
    elif extracted.get("state_ut"):
        values["region_code"] = source.get("region_code") or ""
    event = extracted.get("lifecycle_event")
    if event and event != "none":
        values["_lifecycle_event"] = event
    extracted["source_region"] = {
        "government_level": source.get("government_level", ""),
        "region_code": source.get("region_code", ""),
        "state": source.get("state", ""),
        "district": source.get("district", ""),
    }
    return extracted, values


def _scheme_values_for_comparison(row: Any) -> dict:
    values = dict(row)
    for field in (
        "states", "districts", "categories", "genders", "documents",
        "beneficiary_categories", "occupation_restrictions",
    ):
        try:
            values[field] = json.loads(values.get(field) or "[]")
        except (TypeError, json.JSONDecodeError):
            values[field] = []
    return values


def _persist_discovery_candidate(
    source: dict,
    document: SourceDocument,
    *,
    extracted_data: dict,
    evidence: dict,
    confidence: float | None,
    scheme_values: dict | None = None,
) -> str | None:
    title = str(
        extracted_data.get("scheme_name")
        or extracted_data.get("title")
        or document.title
        or ""
    ).strip()[:300]
    if not title:
        return None

    scheme_row = None
    if scheme_values is not None and document.source_url:
        lifecycle_event = extracted_data.get("lifecycle_event")
        allowed_statuses = (
            "'published', 'inactive'"
            if lifecycle_event in {"discontinued", "reopened", "application_opened", "application_closed"}
            else "'published'"
        )
        with main.connect_db() as db:
            scheme_row = db.execute(
                f"""SELECT * FROM schemes WHERE source_url = ?
                AND status IN ({allowed_statuses}) LIMIT 1""",
                (document.source_url,),
            ).fetchone()
            if not scheme_row and extracted_data.get("scheme_name"):
                scheme_row = db.execute(
                    f"""SELECT * FROM schemes WHERE LOWER(name) = LOWER(?)
                    AND status IN ({allowed_statuses}) ORDER BY status LIMIT 1""",
                    (extracted_data["scheme_name"],),
                ).fetchone()
    candidate_type = "new_scheme"
    previous_values: dict = {}
    changed_fields: list[str] = []
    duplicate_of = None
    if scheme_row:
        previous_values = _scheme_values_for_comparison(scheme_row)
        for field, new_value in scheme_values.items():
            if field in {"region_code", "_lifecycle_event"}:
                continue
            old_value = previous_values.get(field)
            if isinstance(new_value, list):
                old_value = old_value or []
            if old_value != new_value:
                changed_fields.append(field)
        lifecycle_event = extracted_data.get("lifecycle_event")
        if not changed_fields and lifecycle_event in (None, "", "none"):
            return None
        candidate_type = (
            "lifecycle_alert"
            if lifecycle_event not in (None, "", "none")
            else "scheme_update"
        )
    else:
        with main.connect_db() as db:
            duplicate = db.execute(
                "SELECT id FROM schemes WHERE status = 'published' AND LOWER(name) = LOWER(?) LIMIT 1",
                (title,),
            ).fetchone()
            duplicate_of = duplicate["id"] if duplicate else None

    identity = f"{candidate_type}|{scheme_row['id'] if scheme_row else ''}|{document.source_url}"
    candidate_id = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    now = datetime.now(timezone.utc).isoformat()
    extracted_data["source_url"] = document.source_url
    extracted_data["source_title"] = document.title or title
    extracted_data["source_name"] = source["name"]
    extracted_data["source_type"] = source["source_type"]
    extracted_data["source_region"] = {
        "government_level": source.get("government_level", ""),
        "region_code": source.get("region_code", ""),
        "state": source.get("state", ""),
        "district": source.get("district", ""),
    }
    old_subset = {field: previous_values.get(field) for field in changed_fields}
    new_subset = {field: scheme_values.get(field) for field in changed_fields}
    with main.connect_db() as db:
        db.execute(
            """INSERT INTO scheme_discovery_candidates
            (id, candidate_type, scheme_id, source_id, source_url, title, status,
             extracted_data, previous_data, changed_fields, evidence, confidence,
             duplicate_of, first_discovered_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              extracted_data = CASE WHEN scheme_discovery_candidates.status = 'pending'
                THEN excluded.extracted_data ELSE scheme_discovery_candidates.extracted_data END,
              previous_data = CASE WHEN scheme_discovery_candidates.status = 'pending'
                THEN excluded.previous_data ELSE scheme_discovery_candidates.previous_data END,
              changed_fields = CASE WHEN scheme_discovery_candidates.status = 'pending'
                THEN excluded.changed_fields ELSE scheme_discovery_candidates.changed_fields END,
              evidence = CASE WHEN scheme_discovery_candidates.status = 'pending'
                THEN excluded.evidence ELSE scheme_discovery_candidates.evidence END,
              confidence = CASE WHEN scheme_discovery_candidates.status = 'pending'
                THEN excluded.confidence ELSE scheme_discovery_candidates.confidence END,
              last_seen_at = excluded.last_seen_at,
              updated_at = CURRENT_TIMESTAMP""",
            (
                candidate_id,
                candidate_type,
                scheme_row["id"] if scheme_row else None,
                source["id"],
                document.source_url,
                title,
                json.dumps(extracted_data, ensure_ascii=False),
                json.dumps(old_subset, ensure_ascii=False),
                json.dumps(changed_fields, ensure_ascii=False),
                json.dumps(evidence, ensure_ascii=False),
                confidence,
                duplicate_of,
                now,
                now,
            ),
        )
        if scheme_row and not db.execute(
            "SELECT id FROM scheme_change_logs WHERE candidate_id = ? LIMIT 1",
            (candidate_id,),
        ).fetchone():
            db.execute(
                """INSERT INTO scheme_change_logs
                (candidate_id, scheme_id, old_values, new_values, changed_fields, evidence)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    candidate_id,
                    scheme_row["id"],
                    json.dumps(old_subset, ensure_ascii=False),
                    json.dumps(new_subset, ensure_ascii=False),
                    json.dumps(changed_fields),
                    json.dumps(evidence, ensure_ascii=False),
                ),
            )
    return candidate_id


def _scan_registered_source(source: dict) -> dict:
    started_at = datetime.now(timezone.utc).isoformat()
    with main.connect_db() as db:
        cursor = db.execute(
            """INSERT INTO source_scan_logs
            (source_id, source_url, started_at, status)
            VALUES (?, ?, ?, 'running') RETURNING id""",
            (source["id"], source["source_url"], started_at),
        )
        scan_log_id = cursor.fetchone()["id"]

    result = _download_source(
        source["source_url"],
        etag=source.get("etag", ""),
        last_modified=source.get("last_modified", ""),
    )
    candidates: list[str] = []
    docs_found = 0
    error = result.error
    if not error and result.http_status != 304:
        documents = _documents_for_registry_source(source, result)
        docs_found = len(documents)
        for document in documents:
            if document.error:
                error = document.error
                continue
            try:
                from backend.scheme_gemini_extraction import extract_scheme_information

                extraction = extract_scheme_information(
                    document.text,
                    source_url=document.source_url,
                    source_name=source["name"],
                )
            except RuntimeError as extraction_error:
                error = str(extraction_error)
                continue
            if (
                not extraction.data.scheme_name
                and extraction.data.lifecycle_event in (None, "", "none")
            ):
                continue
            extracted_data, scheme_values = _candidate_data_for_extraction(extraction, source)
            candidate_id = _persist_discovery_candidate(
                source,
                document,
                extracted_data=extracted_data,
                evidence={
                    "quotes": [
                        item.model_dump() for item in extraction.data.evidence
                    ],
                    "evidence_warnings": extraction.evidence_warnings,
                    "missing_information": extraction.missing_information,
                },
                confidence=extraction.confidence,
                scheme_values=scheme_values,
            )
            if candidate_id:
                candidates.append(candidate_id)

    completed_at = datetime.now(timezone.utc).isoformat()
    status = "failed" if error else "unchanged" if result.http_status == 304 else "success"
    retry_after = result.retry_after
    if error and not retry_after:
        retry_after = (
            datetime.now(timezone.utc).replace(microsecond=0)
            + timedelta(minutes=30)
        ).isoformat()
    with main.connect_db() as db:
        db.execute(
            """UPDATE scheme_sources SET last_checked_at = ?, last_error = ?,
            last_successful_scan = CASE WHEN ? = '' THEN ? ELSE last_successful_scan END,
            last_discovered_update = CASE WHEN ? > 0 THEN ? ELSE last_discovered_update END,
            etag = CASE WHEN ? <> '' THEN ? ELSE etag END,
            last_modified = CASE WHEN ? <> '' THEN ? ELSE last_modified END,
            content_hash = CASE WHEN ? <> '' THEN ? ELSE content_hash END,
            retry_after = ?, reliability_status = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?""",
            (
                completed_at,
                error,
                error,
                completed_at,
                len(candidates),
                completed_at,
                result.etag,
                result.etag,
                result.last_modified,
                result.last_modified,
                result.content_hash or "",
                result.content_hash or "",
                retry_after or None,
                "reachable"
                if result.http_status is not None
                and 200 <= result.http_status < 400
                else "unavailable",
                source["id"],
            ),
        )
        db.execute(
            """UPDATE source_scan_logs SET completed_at = ?, status = ?,
            http_status = ?, documents_found = ?, candidates_found = ?, error = ?, details = ?
            WHERE id = ?""",
            (
                completed_at,
                status,
                result.http_status,
                docs_found,
                len(candidates),
                error,
                json.dumps({"candidate_ids": candidates}),
                scan_log_id,
            ),
        )
    return {
        "source_id": source["id"],
        "name": source["name"],
        "status": status,
        "http_status": result.http_status,
        "documents_found": docs_found,
        "candidates_found": len(candidates),
        "error": error,
    }


def _claim_job_lock(job_name: str) -> str | None:
    owner = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    expires = (now + timedelta(minutes=45)).isoformat()
    with main.connect_db() as db:
        existing = db.execute(
            "SELECT lock_owner, lock_expires_at FROM scheme_job_locks WHERE job_name = ?",
            (job_name,),
        ).fetchone()
        if existing:
            try:
                lock_expired = datetime.fromisoformat(
                    str(existing["lock_expires_at"]).replace("Z", "+00:00")
                ) <= now
            except (TypeError, ValueError):
                lock_expired = True
            if not lock_expired:
                return None
            db.execute(
                """UPDATE scheme_job_locks SET lock_owner = ?, lock_expires_at = ?
                WHERE job_name = ? AND lock_owner = ?""",
                (owner, expires, job_name, existing["lock_owner"]),
            )
            current = db.execute(
                "SELECT lock_owner FROM scheme_job_locks WHERE job_name = ?",
                (job_name,),
            ).fetchone()
            return owner if current and current["lock_owner"] == owner else None
        try:
            db.execute(
                """INSERT INTO scheme_job_locks(job_name, lock_owner, lock_expires_at)
                VALUES (?, ?, ?)""",
                (job_name, owner, expires),
            )
        except main.INTEGRITY_ERRORS:
            return None
    return owner


def _release_job_lock(job_name: str, owner: str) -> None:
    with main.connect_db() as db:
        db.execute(
            "DELETE FROM scheme_job_locks WHERE job_name = ? AND lock_owner = ?",
            (job_name, owner),
        )


def scan_registered_sources(*, force: bool = False) -> dict:
    job_name = "registered_scheme_source_scan"
    owner = _claim_job_lock(job_name)
    if not owner:
        raise SourceCheckBusy("A registered source scan is already running")
    try:
        now = datetime.now(timezone.utc)
        with main.connect_db() as db:
            rows = [
                dict(row)
                for row in db.execute(
                    """SELECT * FROM scheme_sources
                    WHERE active = 1 ORDER BY last_checked_at, name LIMIT 100"""
                ).fetchall()
            ]
        due_sources = []
        for source in rows:
            if not force and source.get("retry_after"):
                try:
                    if datetime.fromisoformat(
                        str(source["retry_after"]).replace("Z", "+00:00")
                    ) > now:
                        continue
                except (TypeError, ValueError):
                    pass
            if not force and source.get("last_checked_at"):
                try:
                    last_checked = datetime.fromisoformat(
                        str(source["last_checked_at"]).replace("Z", "+00:00")
                    )
                    if last_checked.tzinfo is None:
                        last_checked = last_checked.replace(tzinfo=timezone.utc)
                    if (now - last_checked).total_seconds() < (
                        int(source["monitoring_interval_hours"]) * 3600
                    ):
                        continue
                except (TypeError, ValueError):
                    pass
            due_sources.append(source)

        results = [_scan_registered_source(source) for source in due_sources]
        completed_at = datetime.now(timezone.utc).isoformat()
        return {
            "checked": len(results),
            "candidates": sum(item["candidates_found"] for item in results),
            "errors": sum(item["status"] == "failed" for item in results),
            "checked_at": completed_at,
            "items": results,
        }
    finally:
        _release_job_lock(job_name, owner)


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
