from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError, field_validator
from backend import sarvam


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
DB_PATH = Path(os.getenv("PAHUNCH_DB", BASE_DIR / "data" / "pahunch.db"))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
JWT_SECRET = os.getenv("PAHUNCH_JWT_SECRET", "development-only-change-me")
SARVAM_API_KEY = os.getenv("PAHUNCH_SARVAM_API_KEY", "").strip()
TOKEN_TTL_HOURS = 12
SCHEME_CACHE_TTL = 30
SCHEME_SOURCE_CHECK_INTERVAL_HOURS = int(os.getenv("PAHUNCH_SCHEME_CHECK_INTERVAL_HOURS", "168"))
SCHEME_FEED_CHECK_INTERVAL_HOURS = int(os.getenv("PAHUNCH_SCHEME_FEED_CHECK_INTERVAL_HOURS", "24"))
SCHEME_EXPIRY_CHECK_INTERVAL_SECONDS = 24 * 60 * 60
SCHEME_DISCOVERY_MAX_FEEDS = 10
DEFAULT_PIB_FEED_ID = "pib-press-releases-hi"
DEFAULT_PIB_FEED_URL = "https://www.pib.gov.in/RssMain.aspx?ModId=6&Lang=2&Regid=3&reg=48"
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
_scheme_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_request_counts: dict[str, tuple[int, float]] = {}
_scheme_monitor_stop = threading.Event()
_scheme_monitor_thread: threading.Thread | None = None
_scheme_feed_stop = threading.Event()
_scheme_feed_thread: threading.Thread | None = None
_scheme_expiry_stop = threading.Event()
_scheme_expiry_thread: threading.Thread | None = None
_logger = logging.getLogger(__name__)

app = FastAPI(
    title="Pahunch API",
    description="Discover public schemes, check eligibility, and find official application websites.",
    version="1.0.0",
    openapi_url="/api/v1/openapi.json",
    docs_url="/api/v1/docs",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.getenv("PAHUNCH_CORS_ORIGINS", "http://localhost:5173").split(",")
        if origin.strip()
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class DatabaseConnection:
    def __init__(self, connection: Any, postgres: bool):
        self.connection = connection
        self.postgres = postgres

    def execute(self, statement: str, parameters: tuple[Any, ...] = ()) -> Any:
        if self.postgres:
            statement = statement.replace("?", "%s").replace(" LIKE ", " ILIKE ")
        return self.connection.execute(statement, parameters)

    def executemany(self, statement: str, parameters: list[tuple[Any, ...]]) -> Any:
        if self.postgres:
            statement = statement.replace("?", "%s").replace(" LIKE ", " ILIKE ")
            return self.connection.cursor().executemany(statement, parameters)
        return self.connection.executemany(statement, parameters)

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()


@contextmanager
def connect_db() -> Iterator[DatabaseConnection]:
    if DATABASE_URL:
        raw_connection = psycopg.connect(DATABASE_URL, row_factory=dict_row)
        connection = DatabaseConnection(raw_connection, postgres=True)
    else:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        raw_connection = sqlite3.connect(DB_PATH)
        raw_connection.row_factory = sqlite3.Row
        raw_connection.execute("PRAGMA foreign_keys = ON")
        connection = DatabaseConnection(raw_connection, postgres=False)
    try:
        yield connection
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    finally:
        connection.close()


def password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 210_000)
    return f"{salt.hex()}${digest.hex()}"


def password_matches(password: str, encoded: str) -> bool:
    try:
        salt_hex, digest_hex = encoded.split("$", 1)
        actual = password_hash(password, bytes.fromhex(salt_hex)).split("$", 1)[1]
        return hmac.compare_digest(actual, digest_hex)
    except (ValueError, TypeError):
        return False


def encode_segment(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def create_token(user: Any) -> str:
    now = datetime.now(timezone.utc)
    header = encode_segment(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    payload = encode_segment(
        json.dumps(
            {
                "sub": user["id"],
                "email": user["email"],
                "role": user["role"],
                "iat": int(now.timestamp()),
                "exp": int((now + timedelta(hours=TOKEN_TTL_HOURS)).timestamp()),
            }
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode()
    signature = encode_segment(hmac.new(JWT_SECRET.encode(), signing_input, hashlib.sha256).digest())
    return f"{header}.{payload}.{signature}"


def decode_token(token: str) -> dict[str, Any]:
    try:
        header, payload, signature = token.split(".")
        expected = encode_segment(
            hmac.new(JWT_SECRET.encode(), f"{header}.{payload}".encode(), hashlib.sha256).digest()
        )
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid signature")
        decoded = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        claims = json.loads(decoded)
        if claims.get("exp", 0) <= time.time():
            raise ValueError("Expired token")
        return claims
    except (ValueError, TypeError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=401, detail="Invalid or expired access token") from error


def seed_national_schemes(db: DatabaseConnection) -> None:
    catalog_path = BASE_DIR / "national_schemes.json"
    schemes = json.loads(catalog_path.read_text(encoding="utf-8"))
    columns = (
        "id", "name", "department", "category", "summary", "benefit", "max_income",
        "min_age", "max_age", "states", "categories", "genders", "documents",
        "deadline", "featured", "source_url", "last_verified_at", "application_status",
        "window_notes", "is_sample_data", "eligibility_notes", "status", "approval_notes",
        "approved_by", "approved_at", "catalog_source",
    )
    placeholders = ", ".join("?" for _ in columns)
    statement = (
        f"INSERT INTO schemes ({', '.join(columns)}) VALUES ({placeholders}) "
        "ON CONFLICT(id) DO NOTHING"
    )
    values = []
    for scheme in schemes:
        values.append((
            scheme["id"],
            scheme["name"],
            scheme["department"],
            scheme["category"],
            scheme["summary"],
            scheme["benefit"],
            scheme.get("max_income"),
            scheme.get("min_age"),
            scheme.get("max_age"),
            json.dumps(scheme.get("states", [])),
            json.dumps(scheme.get("categories", [])),
            json.dumps(scheme.get("genders", [])),
            json.dumps(scheme["documents"]),
            scheme.get("deadline"),
            int(scheme.get("featured", False)),
            scheme["source_url"],
            scheme["last_verified_at"],
            scheme["application_status"],
            scheme["window_notes"],
            0,
            scheme["eligibility_notes"],
            "draft",
            "Imported from official-source review; requires administrator approval before publication.",
            None,
            None,
            "national_catalog",
        ))
    if values:
        db.executemany(statement, values)
    for scheme in schemes:
        db.execute(
            "UPDATE schemes SET catalog_source = 'national_catalog' WHERE id = ?",
            (scheme["id"],),
        )
    db.execute(
        """UPDATE schemes SET documents = ?, last_verified_at = ?
        WHERE id = ? AND source_url = ? AND documents = ?""",
        (
            json.dumps([
                "Portal detail: registered consumer mobile number for OTP verification",
                "Portal detail: electricity distribution company/utility consumer account number",
                "Portal detail: consumer name, email, service address, state, district, and PIN code",
            ]),
            "2026-11-26",
            "pm-surya-ghar",
            "https://pmsuryaghar.gov.in/",
            json.dumps(["Confirm current requirements on the official application portal"]),
        ),
    )
    db.execute(
        """UPDATE schemes SET documents = ?, min_age = 18, genders = ?, source_url = ?,
        last_verified_at = ?, eligibility_notes = ?
        WHERE id = ? AND source_url = ? AND documents = ?""",
        (
            json.dumps([
                "PMUY application/KYC form in the standard format, with recent photograph and signature",
                "Applicant's Aadhaar card (proof of identity)",
                "Aadhaar cards of all adult family members listed in the ration card or family-composition document",
                "Current-address proof; Aadhaar may be used if it shows the same address, otherwise provide an approved proof of address",
                "Applicant's bank details with a passbook copy or cancelled cheque",
                "Latest ration card, or the state-portal family-details printout where accepted",
                "Government-issued family-composition document if a ration card is unavailable or does not show the family",
                "Signed PMUY deprivation declaration in the prescribed format",
                "For migrant applicants: prescribed self-declaration for address proof and family composition",
            ]),
            json.dumps(["female"]),
            "https://pmuy.gov.in/faq.html",
            "2026-11-26",
            "The official FAQ specifies an adult woman from a poor household, with no LPG connection already held by a family member. Household composition and deprivation rules are not represented by Pahunch's profile fields; verify current official criteria.",
            "pm-ujjwala",
            "https://pmuy.gov.in/index.aspx",
            json.dumps(["Confirm current requirements with the official portal or LPG distributor"]),
        ),
    )
    db.execute(
        """UPDATE schemes SET documents = ?, min_age = 18, source_url = ?,
        last_verified_at = ?, eligibility_notes = ?
        WHERE id = ? AND source_url = ? AND documents = ?""",
        (
            json.dumps([
                "Aadhaar card",
                "Mobile number for registration",
                "Bank account details",
                "Ration card",
                "If there is no ration card: Aadhaar cards of all family members",
                "Additional documents or information requested by the Ministry of MSME",
            ]),
            "https://pmvishwakarma.gov.in/Home/FAQ",
            "2026-11-26",
            "The official FAQ limits eligibility to 18 specified traditional trades and includes self-employment, family, government-service, and prior-loan conditions not represented by Pahunch's profile fields. Verify current official rules.",
            "pm-vishwakarma",
            "https://pmvishwakarma.gov.in/",
            json.dumps(["Confirm current requirements on the official portal or authorized registration channel"]),
        ),
    )


def seed_default_discovery_feed(db: DatabaseConnection) -> None:
    seed_key = "default_pib_feed_seeded"
    if db.execute("SELECT value FROM app_settings WHERE key = ?", (seed_key,)).fetchone():
        return
    feed_count = db.execute(
        "SELECT COUNT(*) AS count FROM scheme_discovery_feeds"
    ).fetchone()["count"]
    if feed_count < SCHEME_DISCOVERY_MAX_FEEDS:
        db.execute(
            """INSERT INTO scheme_discovery_feeds(id, name, feed_url)
            VALUES (?, ?, ?) ON CONFLICT DO NOTHING""",
            (
                DEFAULT_PIB_FEED_ID,
                "PIB General Press Releases (Hindi)",
                DEFAULT_PIB_FEED_URL,
            ),
        )
    db.execute(
        """INSERT INTO app_settings(key, value) VALUES (?, ?)
        ON CONFLICT DO NOTHING""",
        (seed_key, "1"),
    )


def initialize_database() -> None:
    if DATABASE_URL and (
        JWT_SECRET == "development-only-change-me" or len(JWT_SECRET) < 32
    ):
        raise RuntimeError("Set PAHUNCH_JWT_SECRET to a strong private value before using hosted PostgreSQL.")
    with connect_db() as db:
        integer_primary_key = (
            "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"
            if DATABASE_URL
            else "INTEGER PRIMARY KEY AUTOINCREMENT"
        )
        schema = f"""
            CREATE TABLE IF NOT EXISTS users (
                id {integer_primary_key},
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'citizen' CHECK(role IN ('citizen', 'admin')),
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS profiles (
                user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                age INTEGER CHECK(age BETWEEN 0 AND 120),
                annual_income INTEGER CHECK(annual_income >= 0),
                state TEXT NOT NULL DEFAULT '',
                category TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '',
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS schemes (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                department TEXT NOT NULL,
                category TEXT NOT NULL,
                summary TEXT NOT NULL,
                benefit TEXT NOT NULL,
                max_income INTEGER,
                min_age INTEGER,
                max_age INTEGER,
                states TEXT NOT NULL DEFAULT '[]',
                categories TEXT NOT NULL DEFAULT '[]',
                genders TEXT NOT NULL DEFAULT '[]',
                documents TEXT NOT NULL DEFAULT '[]',
                deadline TEXT,
                featured INTEGER NOT NULL DEFAULT 0,
                source_url TEXT NOT NULL DEFAULT '',
                last_verified_at TEXT NOT NULL DEFAULT '',
                application_status TEXT NOT NULL DEFAULT 'not_stated' CHECK(application_status IN ('open','seasonal','closed','not_stated')),
                window_notes TEXT NOT NULL DEFAULT '',
                is_sample_data INTEGER NOT NULL DEFAULT 1,
                eligibility_notes TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','published','rejected','inactive')),
                approval_notes TEXT NOT NULL DEFAULT '',
                catalog_source TEXT NOT NULL DEFAULT 'manual',
                approved_by INTEGER REFERENCES users(id),
                approved_at TIMESTAMP WITHOUT TIME ZONE,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                id {integer_primary_key},
                actor_user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                action_type TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                before_data TEXT NOT NULL DEFAULT '{{}}',
                after_data TEXT NOT NULL DEFAULT '{{}}',
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS scheme_source_checks (
                scheme_id TEXT PRIMARY KEY REFERENCES schemes(id) ON DELETE CASCADE,
                content_hash TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT,
                http_status INTEGER,
                last_error TEXT NOT NULL DEFAULT '',
                changed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS scheme_discovery_feeds (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                feed_url TEXT NOT NULL UNIQUE,
                last_checked_at TEXT,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS volunteer_applications (
                user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                message TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
                reviewed_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                reviewed_at TIMESTAMP WITHOUT TIME ZONE,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS help_requests (
                id {integer_primary_key},
                citizen_user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                scheme_id TEXT NOT NULL REFERENCES schemes(id) ON DELETE RESTRICT,
                message TEXT NOT NULL DEFAULT '',
                contact_consent INTEGER NOT NULL DEFAULT 0 CHECK(contact_consent IN (0, 1)),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','claimed','completed','cancelled')),
                claimed_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS help_messages (
                id {integer_primary_key},
                help_request_id {'BIGINT' if DATABASE_URL else 'INTEGER'} NOT NULL REFERENCES help_requests(id) ON DELETE CASCADE,
                sender_user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} NOT NULL REFERENCES users(id) ON DELETE RESTRICT,
                message TEXT NOT NULL,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_schemes_category ON schemes(category);
            CREATE INDEX IF NOT EXISTS idx_help_requests_status ON help_requests(status, claimed_by);
            CREATE INDEX IF NOT EXISTS idx_help_messages_request ON help_messages(help_request_id, id);
        """
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)
        if DATABASE_URL:
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS source_url TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS last_verified_at TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS application_status TEXT NOT NULL DEFAULT 'not_stated'")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS window_notes TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS is_sample_data INTEGER NOT NULL DEFAULT 1")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS eligibility_notes TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'draft'")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS approval_notes TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS catalog_source TEXT NOT NULL DEFAULT 'manual'")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS approved_by INTEGER")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP WITHOUT TIME ZONE")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP")
            db.execute("ALTER TABLE schemes ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP")
        else:
            columns = {column["name"] for column in db.execute("PRAGMA table_info(schemes)").fetchall()}
            if "source_url" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN source_url TEXT NOT NULL DEFAULT ''")
            if "last_verified_at" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN last_verified_at TEXT NOT NULL DEFAULT ''")
            if "application_status" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN application_status TEXT NOT NULL DEFAULT 'not_stated'")
            if "window_notes" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN window_notes TEXT NOT NULL DEFAULT ''")
            if "is_sample_data" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN is_sample_data INTEGER NOT NULL DEFAULT 1")
            if "eligibility_notes" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN eligibility_notes TEXT NOT NULL DEFAULT ''")
            if "status" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN status TEXT NOT NULL DEFAULT 'draft'")
            if "approval_notes" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN approval_notes TEXT NOT NULL DEFAULT ''")
            if "catalog_source" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN catalog_source TEXT NOT NULL DEFAULT 'manual'")
            if "approved_by" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN approved_by INTEGER")
            if "approved_at" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN approved_at TEXT")
            if "created_at" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")
            if "updated_at" not in columns:
                db.execute("ALTER TABLE schemes ADD COLUMN updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP")
        db.execute("CREATE INDEX IF NOT EXISTS idx_schemes_status ON schemes(status)")
        db.executemany(
            "UPDATE schemes SET source_url = ? WHERE id = ? AND (source_url IS NULL OR source_url = '')",
            [
                ("https://pmkisan.gov.in/", "pm-kisan"),
                ("https://pmjay.gov.in/", "ayushman-bharat"),
                ("https://pmay-urban.gov.in/", "pm-awas-urban"),
                ("https://www.indiapost.gov.in/", "sukanya-samriddhi"),
                ("https://scholarships.gov.in/", "national-scholarship"),
                ("https://www.mudra.org.in/", "pm-mudra"),
            ],
        )
        db.execute(
            """UPDATE schemes SET status = 'draft', approved_at = NULL, last_verified_at = ''
            WHERE is_sample_data = 1 AND status = 'published' AND approved_by IS NULL"""
        )
        if db.execute("SELECT COUNT(*) AS count FROM schemes").fetchone()["count"] == 0:
            db.executemany(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, max_income, min_age, max_age,
                 states, categories, genders, documents, deadline, featured, source_url, last_verified_at, is_sample_data, status)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    ("pm-kisan", "PM-KISAN Samman Nidhi", "Ministry of Agriculture", "Agriculture",
                     "Income support for eligible landholding farmer families.", "₹6,000 per year", None, 18, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Land ownership records", "Bank passbook"]),
                     None, 1, "https://pmkisan.gov.in/", "", 1, "draft"),
                    ("ayushman-bharat", "Ayushman Bharat PM-JAY", "Ministry of Health", "Healthcare",
                     "Cashless hospital cover for eligible families at empanelled hospitals.", "Health cover up to ₹5 lakh per family", 300000, 0, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Ration card", "Income certificate"]),
                     None, 1, "https://pmjay.gov.in/", "", 1, "draft"),
                    ("pm-awas-urban", "PM Awas Yojana – Urban 2.0", "Ministry of Housing", "Housing",
                     "Support to eligible urban families seeking a pucca home.", "Housing assistance up to ₹2.5 lakh", 900000, 18, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Income certificate", "Proof of no pucca house"]),
                     None, 1, "https://pmay-urban.gov.in/", "", 1, "draft"),
                    ("sukanya-samriddhi", "Sukanya Samriddhi Yojana", "Ministry of Finance", "Education",
                     "Long-term savings account for the future of a girl child under 10.", "Tax-saving savings account with competitive interest", None, 0, 10,
                     "[]", "[]", json.dumps(["female"]), json.dumps(["Girl child's birth certificate", "Parent/guardian Aadhaar", "Address proof"]),
                     None, 0, "https://www.indiapost.gov.in/", "", 1, "draft"),
                    ("national-scholarship", "National Scholarship Portal", "Ministry of Education", "Education",
                     "A single-window portal for central and state student scholarships.", "Scholarship support varies by programme", 250000, 16, 30,
                     "[]", "[]", "[]", json.dumps(["Previous-year marksheet", "Income certificate", "Bank account details", "Aadhaar card"]),
                     None, 0, "https://scholarships.gov.in/", "", 1, "draft"),
                    ("pm-mudra", "Pradhan Mantri MUDRA Yojana", "Ministry of Finance", "Business",
                     "Loans for small businesses and micro-enterprises through lending institutions.", "Collateral-free business loans up to ₹20 lakh", None, 18, None,
                     "[]", "[]", "[]", json.dumps(["Business plan", "Identity proof", "Address proof", "Bank statements"]),
                     None, 0, "https://www.mudra.org.in/", "", 1, "draft"),
                ],
            )
        seed_national_schemes(db)
        seed_default_discovery_feed(db)
        demo = db.execute("SELECT id FROM users WHERE email = ?", ("demo@pahunch.in",)).fetchone()
        if not DATABASE_URL and not demo:
            cursor = db.execute(
                "INSERT INTO users(email, password_hash, full_name) VALUES (?, ?, ?) RETURNING id",
                ("demo@pahunch.in", password_hash("Pahunch123!"), "Aarav Sharma"),
            )
            db.execute(
                "INSERT INTO profiles(user_id, age, annual_income, state, category, gender) VALUES (?, ?, ?, ?, ?, ?)",
                (cursor.fetchone()["id"], 24, 240000, "Uttar Pradesh", "General", "male"),
            )
def expire_due_schemes(today: date | None = None) -> int:
    current_date = (today or date.today()).isoformat()
    with connect_db() as db:
        expired = db.execute(
            "SELECT id FROM schemes WHERE status = 'published' AND deadline IS NOT NULL AND deadline < ?",
            (current_date,),
        ).fetchall()
        if not expired:
            return 0
        db.execute(
            """UPDATE schemes SET status = 'inactive', application_status = 'closed',
            updated_at = CURRENT_TIMESTAMP
            WHERE status = 'published' AND deadline IS NOT NULL AND deadline < ?""",
            (current_date,),
        )
    _scheme_cache.clear()
    _logger.info("Archived %d schemes whose application deadline passed", len(expired))
    return len(expired)


def _run_scheme_expiry_scheduler() -> None:
    while not _scheme_expiry_stop.is_set():
        try:
            expire_due_schemes()
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Scheduled scheme expiry check could not update the database")
        if _scheme_expiry_stop.wait(SCHEME_EXPIRY_CHECK_INTERVAL_SECONDS):
            return


@app.on_event("startup")
def on_startup() -> None:
    initialize_database()
    _scheme_expiry_stop.clear()
    global _scheme_expiry_thread
    _scheme_expiry_thread = threading.Thread(
        target=_run_scheme_expiry_scheduler,
        name="pahunch-scheme-expiry-scheduler",
        daemon=True,
    )
    _scheme_expiry_thread.start()
    if SCHEME_SOURCE_CHECK_INTERVAL_HOURS > 0:
        _scheme_monitor_stop.clear()
        global _scheme_monitor_thread
        _scheme_monitor_thread = threading.Thread(
            target=_run_scheme_source_monitor,
            name="pahunch-scheme-source-monitor",
            daemon=True,
        )
        _scheme_monitor_thread.start()
    if SCHEME_FEED_CHECK_INTERVAL_HOURS > 0:
        _scheme_feed_stop.clear()
        global _scheme_feed_thread
        _scheme_feed_thread = threading.Thread(
            target=_run_scheme_feed_discovery_scheduler,
            name="pahunch-scheme-feed-discovery",
            daemon=True,
        )
        _scheme_feed_thread.start()


def _run_scheme_source_monitor() -> None:
    if _scheme_monitor_stop.wait(60):
        return
    from backend.scheme_source_monitor import SourceCheckBusy, check_sources

    while not _scheme_monitor_stop.is_set():
        try:
            result = check_sources()
        except SourceCheckBusy:
            _logger.info("Skipped scheduled scheme source check because another check is running")
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Scheduled scheme source check could not update the database")
        else:
            _logger.info(
                "Scheduled scheme source check completed: %d checked, %d changed, %d errors",
                result["checked"],
                result["changed"],
                result["errors"],
            )
        if _scheme_monitor_stop.wait(SCHEME_SOURCE_CHECK_INTERVAL_HOURS * 3600):
            return


def _run_scheme_feed_discovery_scheduler() -> None:
    if _scheme_feed_stop.wait(60):
        return
    from backend.scheme_feed_discovery import scan_discovery_feeds

    while not _scheme_feed_stop.is_set():
        try:
            discovery = scan_discovery_feeds()
        except RuntimeError:
            _logger.info("Skipped scheduled official-feed scan because another scan is running")
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Scheduled official-feed scan could not update the database")
        else:
            _logger.info(
                "Scheduled official-feed scan completed: %d feeds, %d candidates, %d errors",
                discovery["feeds_checked"],
                discovery["imported"],
                discovery["errors"],
            )
        if _scheme_feed_stop.wait(SCHEME_FEED_CHECK_INTERVAL_HOURS * 3600):
            return


@app.on_event("shutdown")
def stop_scheme_source_monitor() -> None:
    _scheme_monitor_stop.set()
    if _scheme_monitor_thread:
        _scheme_monitor_thread.join(timeout=2)


@app.on_event("shutdown")
def stop_scheme_feed_scheduler() -> None:
    _scheme_feed_stop.set()
    if _scheme_feed_thread:
        _scheme_feed_thread.join(timeout=2)


@app.on_event("shutdown")
def stop_scheme_expiry_scheduler() -> None:
    _scheme_expiry_stop.set()
    if _scheme_expiry_thread:
        _scheme_expiry_thread.join(timeout=2)


@app.middleware("http")
async def basic_rate_limit(request: Request, call_next: Any) -> Response:
    now = time.monotonic()
    key = request.client.host if request.client else "unknown"
    count, window_start = _request_counts.get(key, (0, now))
    if now - window_start >= 60:
        count, window_start = 0, now
    if count >= 120:
        return Response(
            content='{"detail":"Rate limit exceeded. Try again shortly."}',
            status_code=429,
            media_type="application/json",
            headers={"Retry-After": "60"},
        )
    _request_counts[key] = (count + 1, window_start)
    return await call_next(request)


def current_user(authorization: str | None = Header(default=None)) -> Any:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sign in to continue")
    claims = decode_token(authorization[7:])
    with connect_db() as db:
        user = db.execute("SELECT * FROM users WHERE id = ?", (claims["sub"],)).fetchone()
    if not user:
        raise HTTPException(status_code=401, detail="Account no longer exists")
    return user


def admin_user(user: Any = Depends(current_user)) -> Any:
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def profile_for(user_id: int, db: DatabaseConnection) -> dict[str, Any]:
    row = db.execute("SELECT * FROM profiles WHERE user_id = ?", (user_id,)).fetchone()
    if not row:
        return {"age": None, "annual_income": None, "state": "", "category": "", "gender": ""}
    return dict(row)


def profile_is_complete(profile: dict[str, Any]) -> bool:
    return all(profile.get(field) not in (None, "") for field in ("age", "annual_income", "state"))


def require_complete_profile(user_id: int, db: DatabaseConnection) -> dict[str, Any]:
    profile = profile_for(user_id, db)
    if not profile_is_complete(profile):
        raise HTTPException(
            status_code=409,
            detail={"message": "Complete your age, annual household income, and state in your profile first.", "profile_required": True},
        )
    return profile


def scheme_dict(row: Any) -> dict[str, Any]:
    scheme = dict(row)
    for field in ("states", "categories", "genders", "documents"):
        if scheme.get(field) not in (None, ""):
            try:
                scheme[field] = json.loads(scheme[field])
            except (TypeError, json.JSONDecodeError):
                scheme[field] = []
    scheme["featured"] = bool(scheme.get("featured", 0))
    scheme["is_sample_data"] = bool(scheme.get("is_sample_data", 0))
    scheme["status"] = scheme.get("status", "draft")
    scheme["application_status"] = scheme.get("application_status", "not_stated")
    scheme["window_notes"] = scheme.get("window_notes", "")
    scheme["eligibility_notes"] = scheme.get("eligibility_notes", "")
    scheme["catalog_source"] = scheme.get("catalog_source", "manual")
    return scheme


def record_audit(actor_user_id: int | None, action_type: str, entity_type: str, entity_id: str, before_data: dict[str, Any] | None = None, after_data: dict[str, Any] | None = None) -> None:
    with connect_db() as db:
        db.execute(
            "INSERT INTO audit_logs(actor_user_id, action_type, entity_type, entity_id, before_data, after_data) VALUES (?, ?, ?, ?, ?, ?)",
            (
                actor_user_id,
                action_type,
                entity_type,
                entity_id,
                json.dumps(before_data or {}),
                json.dumps(after_data or {}),
            ),
        )


def eligibility_reasons(scheme: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if scheme["min_age"] is not None or scheme["max_age"] is not None:
        if profile["age"] is None:
            reasons.append("Add your age to check this scheme's criteria.")
        elif scheme["min_age"] is not None and profile["age"] < scheme["min_age"]:
            reasons.append(f"You need to be at least {scheme['min_age']} years old.")
        elif scheme["max_age"] is not None and profile["age"] > scheme["max_age"]:
            reasons.append(f"This scheme is for applicants up to {scheme['max_age']} years old.")
    if scheme["max_income"] is not None:
        if profile["annual_income"] is None:
            reasons.append("Add your annual household income to check this scheme's criteria.")
        elif profile["annual_income"] > scheme["max_income"]:
            reasons.append(f"Annual household income must be ₹{scheme['max_income']:,} or less.")
    if scheme["states"]:
        if not profile["state"]:
            reasons.append("Add your state to check this scheme's criteria.")
        elif profile["state"] not in scheme["states"]:
            reasons.append("This scheme is not available in your state.")
    if scheme["categories"]:
        if not profile["category"]:
            reasons.append("Add your social category to check this scheme's criteria.")
        elif profile["category"] not in scheme["categories"]:
            reasons.append("Your social category does not match this scheme's criteria.")
    if scheme["genders"]:
        if not profile["gender"]:
            reasons.append("Add your gender to check this scheme's criteria.")
        elif profile["gender"].lower() not in scheme["genders"]:
            reasons.append("This scheme is not available for the selected gender.")
    return reasons


def eligibility_status(scheme: dict[str, Any], profile: dict[str, Any]) -> str:
    reasons = eligibility_reasons(scheme, profile)
    if any(not reason.startswith("Add your ") for reason in reasons):
        return "not_eligible"
    has_profile_criteria = any(
        scheme.get(field) not in (None, "", [])
        for field in ("min_age", "max_age", "max_income", "states", "categories", "genders")
    )
    if reasons or scheme.get("eligibility_notes") or not has_profile_criteria:
        return "possibly_eligible"
    return "eligible"


def matched_eligibility_criteria(scheme: dict[str, Any], profile: dict[str, Any]) -> list[str]:
    matches: list[str] = []
    age = profile.get("age")
    if (
        age is not None
        and (scheme.get("min_age") is not None or scheme.get("max_age") is not None)
        and (scheme.get("min_age") is None or age >= scheme["min_age"])
        and (scheme.get("max_age") is None or age <= scheme["max_age"])
    ):
        matches.append("age")
    income = profile.get("annual_income")
    if (
        income is not None
        and scheme.get("max_income") is not None
        and income <= scheme["max_income"]
    ):
        matches.append("annual_income")
    if (
        profile.get("state")
        and scheme.get("states")
        and profile["state"] in scheme["states"]
    ):
        matches.append("state")
    if (
        profile.get("category")
        and scheme.get("categories")
        and profile["category"] in scheme["categories"]
    ):
        matches.append("category")
    if (
        profile.get("gender")
        and scheme.get("genders")
        and profile["gender"].lower() in scheme["genders"]
    ):
        matches.append("gender")
    return matches


def assessed_scheme(scheme: dict[str, Any], profile: dict[str, Any]) -> dict[str, Any]:
    reasons = eligibility_reasons(scheme, profile)
    if scheme.get("eligibility_notes"):
        reasons.append(scheme["eligibility_notes"])
    has_profile_criteria = any(
        scheme.get(field) not in (None, "", [])
        for field in ("min_age", "max_age", "max_income", "states", "categories", "genders")
    )
    if not has_profile_criteria and not scheme.get("eligibility_notes"):
        reasons.append("Verified profile-based eligibility criteria are not available for this scheme.")
    status = eligibility_status(scheme, profile)
    matched_criteria = matched_eligibility_criteria(scheme, profile)
    return {
        **scheme,
        "eligible": status == "eligible",
        "eligibility_status": status,
        "eligibility_reasons": reasons,
        "eligibility_matches": matched_criteria,
        "potential_match": status != "not_eligible" and bool(matched_criteria),
    }


class RegisterInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    full_name: str = Field(min_length=2, max_length=100)


class LoginInput(BaseModel):
    email: EmailStr
    password: str


class ProfileInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    age: int = Field(ge=0, le=120)
    annual_income: int = Field(ge=0, le=100_000_000)
    state: str = Field(min_length=2, max_length=80)
    category: str = Field(default="", max_length=40)
    gender: str = Field(default="", max_length=30)


class ProfilePatchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=0, le=120)
    annual_income: int | None = Field(default=None, ge=0, le=100_000_000)
    state: str | None = Field(default=None, min_length=2, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    gender: str | None = Field(default=None, max_length=30)


class TranslationInput(BaseModel):
    language: str = Field(pattern="^(hi|pa)$")
    texts: list[str] = Field(min_length=1, max_length=30)

    @field_validator("texts")
    @classmethod
    def validate_texts(cls, texts: list[str]) -> list[str]:
        if any(not text.strip() or len(text) > 500 for text in texts):
            raise ValueError("Each translation must contain 1 to 500 characters.")
        if sum(len(text) for text in texts) > 6000:
            raise ValueError("The total translation text is too long.")
        return texts


class AssistantProfileUpdates(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=0, le=120)
    annual_income: int | None = Field(default=None, ge=0, le=100_000_000)
    state: str | None = Field(default=None, min_length=2, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    gender: str | None = Field(default=None, max_length=30)


class AssistantResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reply: str = Field(min_length=1, max_length=1800)
    profile_updates: AssistantProfileUpdates | None = None
    offer_volunteer_help: bool


class AssistantTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(min_length=1, max_length=1000)


class AssistantInput(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    language: str = Field(default="en", pattern="^(en|hi|pa)$")
    conversation: list[AssistantTurn] = Field(default_factory=list, max_length=8)
    cloud_processing_consent: bool = False


class ReviewInput(BaseModel):
    action: str = Field(pattern=r"^(approve|reject|publish|deactivate)$")
    notes: str = Field(default="", max_length=1000)


class VolunteerApplicationInput(BaseModel):
    message: str = Field(default="", max_length=500)


class VolunteerReviewInput(BaseModel):
    action: str = Field(pattern=r"^(approve|reject)$")


class HelpRequestInput(BaseModel):
    scheme_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=5, max_length=1000)
    contact_consent: bool


class HelpMessageInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=2000)


class SchemeInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=3, max_length=160)
    department: str = Field(min_length=2, max_length=160)
    category: str = Field(min_length=2, max_length=50)
    summary: str = Field(min_length=10, max_length=1000)
    benefit: str = Field(min_length=2, max_length=300)
    max_income: int | None = Field(default=None, ge=0, le=100_000_000)
    min_age: int | None = Field(default=None, ge=0, le=120)
    max_age: int | None = Field(default=None, ge=0, le=120)
    states: list[str] = Field(default_factory=list, max_length=40)
    categories: list[str] = Field(default_factory=list, max_length=10)
    genders: list[str] = Field(default_factory=list, max_length=5)
    documents: list[str] = Field(min_length=1, max_length=20)
    deadline: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    featured: bool = False
    source_url: str = Field(min_length=8, max_length=500)
    last_verified_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    application_status: str = Field(default="not_stated", pattern="^(open|seasonal|closed|not_stated)$")
    window_notes: str = Field(default="", max_length=500)
    eligibility_notes: str = Field(default="", max_length=1000)
    is_sample_data: bool = False


class SchemeImportItem(SchemeInput):
    id: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")


class SchemeImportInput(BaseModel):
    items: list[SchemeImportItem] = Field(min_length=1, max_length=100)


class SchemeDiscoveryFeedInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=100)
    feed_url: str = Field(min_length=12, max_length=500)


def validate_scheme_input(payload: SchemeInput) -> dict[str, Any]:
    if payload.min_age is not None and payload.max_age is not None and payload.min_age > payload.max_age:
        raise HTTPException(status_code=422, detail="Minimum age cannot exceed maximum age")
    try:
        parsed_url = urlsplit(payload.source_url)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Scheme source URL is invalid") from error
    if (
        parsed_url.scheme.lower() != "https"
        or not parsed_url.hostname
        or parsed_url.username is not None
        or parsed_url.password is not None
    ):
        raise HTTPException(status_code=422, detail="Scheme source URL must use HTTPS")
    for field_name, value in (("deadline", payload.deadline), ("last_verified_at", payload.last_verified_at)):
        if value:
            try:
                date.fromisoformat(value)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{field_name} must be a valid calendar date") from error
    return {
        **payload.model_dump(exclude={"states", "categories", "genders", "documents", "last_verified_at", "is_sample_data"}),
        "states": json.dumps(payload.states),
        "categories": json.dumps(payload.categories),
        "genders": json.dumps([gender.lower() for gender in payload.genders]),
        "documents": json.dumps(payload.documents),
        "featured": int(payload.featured),
        "last_verified_at": "",
        "application_status": payload.application_status,
        "window_notes": payload.window_notes,
        "is_sample_data": int(payload.is_sample_data),
    }


def insert_scheme_record(
    db: DatabaseConnection,
    scheme_id: str,
    scheme: dict[str, Any],
    catalog_source: str,
) -> dict[str, Any]:
    record = {
        **scheme,
        "id": scheme_id,
        "status": "draft",
        "approval_notes": (
            "Imported from a dataset; requires administrator review."
            if catalog_source == "dataset_import"
            else (
                "Discovered in an official announcement feed. Verify the scheme details, "
                "eligibility, benefit, application dates, documents, and application URL before publishing."
                if catalog_source == "official_feed"
                else ""
            )
        ),
        "approved_by": None,
        "approved_at": None,
        "catalog_source": catalog_source,
    }
    columns = (
        "id", "name", "department", "category", "summary", "benefit", "max_income",
        "min_age", "max_age", "states", "categories", "genders", "documents",
        "deadline", "featured", "source_url", "last_verified_at", "application_status",
        "window_notes", "eligibility_notes", "is_sample_data", "status", "approval_notes",
        "approved_by", "approved_at", "catalog_source",
    )
    placeholders = ", ".join("?" for _ in columns)
    db.execute(
        f"INSERT INTO schemes ({', '.join(columns)}) VALUES ({placeholders})",
        tuple(record[column] for column in columns),
    )
    return scheme_dict(db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone())


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "Pahunch API",
        "version": "1.0.0",
        "storage": "Neon PostgreSQL" if DATABASE_URL else "Local SQLite",
    }


@lru_cache(maxsize=4096)
def _translate_cached(text: str, language: str) -> str:
    if not SARVAM_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Dynamic translations require PAHUNCH_SARVAM_API_KEY in the backend environment.",
        )
    try:
        return sarvam.translate_text(text, language, SARVAM_API_KEY)
    except sarvam.SarvamServiceError as error:
        _logger.warning("Sarvam translation failed: %s", error)
        raise HTTPException(status_code=502, detail=str(error)) from error


@app.post("/api/v1/translations/translate")
def translate_texts(payload: TranslationInput) -> dict[str, Any]:
    unique_texts = list(dict.fromkeys(payload.texts))

    if not SARVAM_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Dynamic translations require PAHUNCH_SARVAM_API_KEY in the backend environment.",
        )

    def translate_one(text: str) -> tuple[str, str | None]:
        try:
            return text, _translate_cached(text, payload.language)
        except HTTPException:
            return text, None

    with ThreadPoolExecutor(max_workers=min(5, len(unique_texts))) as executor:
        results = list(executor.map(translate_one, unique_texts))
    translations = {text: translation for text, translation in results if translation}
    failed_texts = [text for text, translation in results if not translation]
    if failed_texts:
        _logger.warning(
            "Live translation could not translate %d of %d text entries",
            len(failed_texts),
            len(unique_texts),
        )
    return {
        "language": payload.language,
        "translations": translations,
        "failed_texts": failed_texts,
    }


@app.post("/api/v1/auth/register", status_code=201)
def register(payload: RegisterInput) -> dict[str, Any]:
    with connect_db() as db:
        try:
            cursor = db.execute(
                """INSERT INTO users(email, password_hash, full_name)
                VALUES (?, ?, ?) RETURNING id""",
                (payload.email.lower(), password_hash(payload.password), payload.full_name),
            )
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="An account with this email already exists") from error
        user = db.execute("SELECT * FROM users WHERE id = ?", (cursor.fetchone()["id"],)).fetchone()
        db.execute("INSERT INTO profiles(user_id) VALUES (?)", (user["id"],))
    return {"message": "Account created. You can sign in now."}


@app.post("/api/v1/auth/login")
def login(payload: LoginInput) -> dict[str, Any]:
    with connect_db() as db:
        user = db.execute("SELECT * FROM users WHERE email = ?", (payload.email.lower(),)).fetchone()
        if not user or not password_matches(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Email or password is incorrect")
        return {"access_token": create_token(user), "token_type": "bearer", "user": user_summary(user, db)}


def user_summary(user: Any, db: DatabaseConnection) -> dict[str, Any]:
    volunteer = db.execute(
        "SELECT status FROM volunteer_applications WHERE user_id = ?",
        (user["id"],),
    ).fetchone()
    return {
        "id": user["id"],
        "email": user["email"],
        "full_name": user["full_name"],
        "role": user["role"],
        "volunteer_status": volunteer["status"] if volunteer else "not_applied",
        "profile": profile_for(user["id"], db),
    }


def require_approved_volunteer(user: Any, db: DatabaseConnection) -> None:
    application = db.execute(
        "SELECT status FROM volunteer_applications WHERE user_id = ?",
        (user["id"],),
    ).fetchone()
    if not application or application["status"] != "approved":
        raise HTTPException(status_code=403, detail="Approved volunteer access required")


def help_request_dict(row: Any) -> dict[str, Any]:
    request = dict(row)
    request["contact_consent"] = bool(request.get("contact_consent"))
    return request


def utc_timestamp(value: Any) -> str:
    if isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@app.post("/api/v1/volunteer/applications", status_code=201)
def apply_to_volunteer(payload: VolunteerApplicationInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        existing = db.execute(
            "SELECT status FROM volunteer_applications WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        if existing and existing["status"] == "approved":
            raise HTTPException(status_code=409, detail="Volunteer access is already approved")
        if existing and existing["status"] == "pending":
            raise HTTPException(status_code=409, detail="Your volunteer application is already awaiting admin review")
        db.execute(
            """INSERT INTO volunteer_applications(user_id, message, status)
            VALUES (?, ?, 'pending')
            ON CONFLICT(user_id) DO UPDATE SET message = excluded.message, status = 'pending',
            reviewed_by = NULL, reviewed_at = NULL, created_at = CURRENT_TIMESTAMP""",
            (user["id"], payload.message),
        )
        result = db.execute(
            "SELECT user_id, message, status, created_at FROM volunteer_applications WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
    return dict(result)


@app.get("/api/v1/admin/volunteer-applications")
def list_volunteer_applications(user: Any = Depends(admin_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            """SELECT va.user_id, va.message, va.status, va.created_at, va.reviewed_at,
            u.full_name, u.email
            FROM volunteer_applications va JOIN users u ON u.id = va.user_id
            ORDER BY CASE va.status WHEN 'pending' THEN 0 WHEN 'approved' THEN 1 ELSE 2 END,
            va.created_at DESC"""
        ).fetchall()
    items = [dict(record) for record in records]
    return {"items": items, "total": len(items)}


@app.post("/api/v1/admin/volunteer-applications/{volunteer_user_id}/review")
def review_volunteer_application(
    volunteer_user_id: int,
    payload: VolunteerReviewInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    with connect_db() as db:
        existing = db.execute(
            "SELECT * FROM volunteer_applications WHERE user_id = ?",
            (volunteer_user_id,),
        ).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Volunteer application not found")
        next_status = "approved" if payload.action == "approve" else "rejected"
        db.execute(
            """UPDATE volunteer_applications
            SET status = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP
            WHERE user_id = ?""",
            (next_status, user["id"], volunteer_user_id),
        )
        if next_status == "approved":
            available_volunteers = db.execute(
                """SELECT COUNT(*) AS total FROM volunteer_applications va
                WHERE va.status = 'approved'"""
            ).fetchone()["total"]
        else:
            available_volunteers = 0
        if available_volunteers == 1:
            db.execute(
                """UPDATE help_requests
                SET status = 'claimed', claimed_by = ?, updated_at = CURRENT_TIMESTAMP
                WHERE status = 'open' AND claimed_by IS NULL AND citizen_user_id <> ?""",
                (volunteer_user_id, volunteer_user_id),
            )
        reviewed = db.execute(
            """SELECT va.user_id, va.message, va.status, va.created_at, va.reviewed_at,
            u.full_name, u.email FROM volunteer_applications va
            JOIN users u ON u.id = va.user_id WHERE va.user_id = ?""",
            (volunteer_user_id,),
        ).fetchone()
    record_audit(user["id"], payload.action, "volunteer_application", str(volunteer_user_id), dict(existing), dict(reviewed))
    return dict(reviewed)


@app.post("/api/v1/help-requests", status_code=201)
def create_help_request(payload: HelpRequestInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    if not payload.contact_consent:
        raise HTTPException(status_code=422, detail="Consent is required before sharing your contact details with an approved volunteer.")
    with connect_db() as db:
        scheme = db.execute(
            "SELECT id FROM schemes WHERE id = ? AND status = 'published'",
            (payload.scheme_id,),
        ).fetchone()
        if not scheme:
            raise HTTPException(status_code=404, detail="Published scheme not found")
        volunteer = db.execute(
            """SELECT u.id FROM users u
            JOIN volunteer_applications va ON va.user_id = u.id
            WHERE va.status = 'approved' AND u.id <> ?
            ORDER BY (
                SELECT COUNT(*) FROM help_requests active
                WHERE active.claimed_by = u.id AND active.status = 'claimed'
            ), u.id
            LIMIT 1""",
            (user["id"],),
        ).fetchone()
        assigned_volunteer_id = volunteer["id"] if volunteer else None
        request_status = "claimed" if assigned_volunteer_id is not None else "open"
        created = db.execute(
            """INSERT INTO help_requests(
                citizen_user_id, scheme_id, message, contact_consent, status, claimed_by
            ) VALUES (?, ?, ?, 1, ?, ?) RETURNING id""",
            (user["id"], payload.scheme_id, payload.message, request_status, assigned_volunteer_id),
        ).fetchone()
        result = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.message, hr.status,
            hr.contact_consent, hr.created_at, hr.claimed_by, v.full_name AS volunteer_name
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            LEFT JOIN users v ON v.id = hr.claimed_by
            WHERE hr.id = ? AND hr.citizen_user_id = ?""",
            (created["id"], user["id"]),
        ).fetchone()
    record_audit(user["id"], "create", "help_request", str(result["id"]), {}, dict(result))
    response = help_request_dict(result)
    response["assignment_message"] = (
        f"Your request was assigned to {result['volunteer_name']}."
        if assigned_volunteer_id is not None
        else "Your request is queued. An approved volunteer will be assigned when one is available."
    )
    return response


@app.get("/api/v1/help-requests/schemes")
def list_help_request_schemes(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            "SELECT id, name, category FROM schemes WHERE status = 'published' ORDER BY name"
        ).fetchall()
    return {"items": [dict(record) for record in records], "total": len(records)}


@app.get("/api/v1/help-requests")
def list_citizen_help_requests(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.message, hr.status,
            hr.contact_consent, hr.created_at, hr.claimed_by, v.full_name AS volunteer_name
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            LEFT JOIN users v ON v.id = hr.claimed_by
            WHERE hr.citizen_user_id = ? ORDER BY hr.created_at DESC""",
            (user["id"],),
        ).fetchall()
    return {"items": [help_request_dict(row) for row in records], "total": len(records)}


@app.delete("/api/v1/help-requests/{request_id}")
def delete_help_request(request_id: int, user: Any = Depends(current_user)) -> dict[str, str]:
    with connect_db() as db:
        deleted = db.execute(
            """DELETE FROM help_requests
            WHERE id = ? AND citizen_user_id = ?
            RETURNING id, scheme_id, status""",
            (request_id, user["id"]),
        ).fetchone()
        if not deleted:
            raise HTTPException(status_code=404, detail="Help request not found")
    record_audit(user["id"], "delete", "help_request", str(request_id), dict(deleted), {})
    return {"status": "deleted", "message": "Help request deleted."}


@app.post("/api/v1/help-requests/{request_id}/cancel")
def cancel_help_request(request_id: int, user: Any = Depends(current_user)) -> dict[str, str]:
    with connect_db() as db:
        cursor = db.execute(
            """UPDATE help_requests SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND citizen_user_id = ? AND status = 'open'""",
            (request_id, user["id"]),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Open help request not found")
    return {"status": "cancelled"}


def help_chat_request(request_id: int, user: Any, db: DatabaseConnection) -> Any:
    record = db.execute(
        """SELECT id, citizen_user_id, claimed_by, status, contact_consent
        FROM help_requests WHERE id = ?""",
        (request_id,),
    ).fetchone()
    if not record:
        raise HTTPException(status_code=404, detail="Help request not found")
    is_citizen = record["citizen_user_id"] == user["id"]
    is_assigned_volunteer = record["claimed_by"] == user["id"]
    if is_assigned_volunteer:
        require_approved_volunteer(user, db)
    if not (is_citizen or is_assigned_volunteer) or not record["contact_consent"]:
        raise HTTPException(status_code=404, detail="Help request not found")
    if record["status"] not in {"claimed", "completed"}:
        raise HTTPException(status_code=409, detail="Chat is available after a volunteer is assigned")
    return record


@app.get("/api/v1/help-requests/{request_id}/messages")
def list_help_messages(request_id: int, user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        help_chat_request(request_id, user, db)
        records = db.execute(
            """SELECT hm.id, hm.sender_user_id, u.full_name AS sender_name,
            hm.message, hm.created_at
            FROM help_messages hm JOIN users u ON u.id = hm.sender_user_id
            WHERE hm.help_request_id = ? ORDER BY hm.id DESC LIMIT 200""",
            (request_id,),
        ).fetchall()
    items = [dict(record) for record in reversed(records)]
    for item in items:
        item["created_at"] = utc_timestamp(item["created_at"])
    return {"items": items, "total": len(items)}


@app.post("/api/v1/help-requests/{request_id}/messages", status_code=201)
def create_help_message(
    request_id: int,
    payload: HelpMessageInput,
    user: Any = Depends(current_user),
) -> dict[str, Any]:
    with connect_db() as db:
        help_request = help_chat_request(request_id, user, db)
        if help_request["status"] != "claimed":
            raise HTTPException(status_code=409, detail="Chat is closed for completed requests")
        created = db.execute(
            """INSERT INTO help_messages(help_request_id, sender_user_id, message)
            VALUES (?, ?, ?) RETURNING id""",
            (request_id, user["id"], payload.message),
        ).fetchone()
        record = db.execute(
            """SELECT hm.id, hm.sender_user_id, u.full_name AS sender_name,
            hm.message, hm.created_at
            FROM help_messages hm JOIN users u ON u.id = hm.sender_user_id
            WHERE hm.id = ?""",
            (created["id"],),
        ).fetchone()
    response = dict(record)
    response["created_at"] = utc_timestamp(response["created_at"])
    return response


@app.get("/api/v1/volunteer/help-requests")
def list_volunteer_help_requests(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        require_approved_volunteer(user, db)
        available_volunteers = db.execute(
            "SELECT COUNT(*) AS total FROM volunteer_applications WHERE status = 'approved'"
        ).fetchone()["total"]
        if available_volunteers == 1:
            db.execute(
                """UPDATE help_requests
                SET status = 'claimed', claimed_by = ?, updated_at = CURRENT_TIMESTAMP
                WHERE status = 'open' AND claimed_by IS NULL AND citizen_user_id <> ?""",
                (user["id"], user["id"]),
            )
        records = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.message, hr.status,
            hr.created_at, hr.claimed_by,
            CASE WHEN hr.claimed_by = ? THEN c.full_name ELSE NULL END AS citizen_name,
            CASE WHEN hr.claimed_by = ? AND hr.contact_consent = 1 THEN c.email ELSE NULL END AS citizen_email
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            JOIN users c ON c.id = hr.citizen_user_id
            WHERE hr.status = 'open' OR hr.claimed_by = ?
            ORDER BY CASE hr.status WHEN 'open' THEN 0 ELSE 1 END, hr.created_at""",
            (user["id"], user["id"], user["id"]),
        ).fetchall()
    return {"items": [dict(record) for record in records], "total": len(records)}


@app.post("/api/v1/volunteer/help-requests/{request_id}/claim")
def claim_help_request(request_id: int, user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        require_approved_volunteer(user, db)
        claimed = db.execute(
            """UPDATE help_requests SET status = 'claimed', claimed_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'open' AND claimed_by IS NULL RETURNING id""",
            (user["id"], request_id),
        ).fetchone()
        if not claimed:
            raise HTTPException(status_code=409, detail="This request is no longer available to claim")
        result = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.message, hr.status,
            hr.created_at, c.full_name AS citizen_name,
            CASE WHEN hr.contact_consent = 1 THEN c.email ELSE NULL END AS citizen_email
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            JOIN users c ON c.id = hr.citizen_user_id WHERE hr.id = ?""",
            (request_id,),
        ).fetchone()
    record_audit(user["id"], "claim", "help_request", str(request_id), {}, dict(result))
    return dict(result)


@app.post("/api/v1/volunteer/help-requests/{request_id}/complete")
def complete_help_request(request_id: int, user: Any = Depends(current_user)) -> dict[str, str]:
    with connect_db() as db:
        require_approved_volunteer(user, db)
        cursor = db.execute(
            """UPDATE help_requests SET status = 'completed', updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND claimed_by = ? AND status = 'claimed'""",
            (request_id, user["id"]),
        )
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Claimed request not found")
    record_audit(user["id"], "complete", "help_request", str(request_id))
    return {"status": "completed"}


@app.get("/api/v1/auth/me")
def me(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        return user_summary(user, db)


@app.get("/api/v1/profile")
def get_profile(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        return profile_for(user["id"], db)


@app.put("/api/v1/profile")
def update_profile(payload: ProfileInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        db.execute(
            """INSERT INTO profiles(user_id, age, annual_income, state, category, gender, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET age=excluded.age, annual_income=excluded.annual_income,
            state=excluded.state, category=excluded.category, gender=excluded.gender, updated_at=CURRENT_TIMESTAMP""",
            (user["id"], payload.age, payload.annual_income, payload.state, payload.category, payload.gender),
        )
        return profile_for(user["id"], db)


@app.patch("/api/v1/profile")
def patch_profile(payload: ProfilePatchInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    updates = payload.model_dump(exclude_unset=True)
    if not updates:
        raise HTTPException(status_code=422, detail="Provide at least one profile field to update.")
    full_name = updates.pop("full_name", None)
    with connect_db() as db:
        if full_name is not None:
            db.execute("UPDATE users SET full_name = ? WHERE id = ?", (full_name, user["id"]))
        if updates:
            profile = profile_for(user["id"], db)
            profile.update(updates)
            db.execute(
                """INSERT INTO profiles(user_id, age, annual_income, state, category, gender, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET age=excluded.age,
                annual_income=excluded.annual_income, state=excluded.state,
                category=excluded.category, gender=excluded.gender, updated_at=CURRENT_TIMESTAMP""",
                (
                    user["id"],
                    profile.get("age"),
                    profile.get("annual_income"),
                    profile.get("state") or "",
                    profile.get("category") or "",
                    profile.get("gender") or "",
                ),
            )
        current_profile = profile_for(user["id"], db)
        current_name = db.execute("SELECT full_name FROM users WHERE id = ?", (user["id"],)).fetchone()["full_name"]
    return {"profile": current_profile, "full_name": current_name}


@app.get("/api/v1/admin/profiles")
def list_profiles(user: Any = Depends(admin_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            """SELECT u.id AS user_id, u.full_name, u.email, u.role, u.created_at AS account_created_at,
            p.age, p.annual_income, p.state, p.category, p.gender, p.updated_at AS profile_updated_at
            FROM users u LEFT JOIN profiles p ON p.user_id = u.id
            ORDER BY u.created_at DESC, u.id DESC"""
        ).fetchall()
        return {"items": [dict(record) for record in records], "total": len(records)}


@app.get("/api/v1/admin/schemes")
def list_admin_schemes(
    status: str | None = Query(default=None),
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    with connect_db() as db:
        params: list[str] = []
        if status:
            if status not in {"draft", "published", "rejected", "inactive"}:
                raise HTTPException(status_code=400, detail="Unsupported scheme status filter")
            where_clause = " WHERE status = ?"
            params.append(status)
        else:
            where_clause = " WHERE status <> ?"
            params.append("inactive")
        records = db.execute(
            f"SELECT * FROM schemes{where_clause} ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'published' THEN 1 WHEN 'rejected' THEN 2 WHEN 'inactive' THEN 3 ELSE 4 END, name",
            tuple(params),
        ).fetchall()
        return {"items": [scheme_dict(row) for row in records], "total": len(records)}


@app.get("/api/v1/admin/schemes/source-checks")
def list_scheme_source_checks(user: Any = Depends(admin_user)) -> dict[str, Any]:
    from backend.scheme_source_monitor import get_source_checks

    return get_source_checks()


@app.post("/api/v1/admin/schemes/check-sources")
def run_scheme_source_checks(user: Any = Depends(admin_user)) -> dict[str, Any]:
    from backend.scheme_source_monitor import SourceCheckBusy, check_sources

    try:
        result = check_sources()
    except SourceCheckBusy as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    record_audit(
        user["id"],
        "check",
        "scheme_sources",
        "all",
        {},
        {"checked": result["checked"], "changed": result["changed"], "errors": result["errors"]},
    )
    return result


@app.get("/api/v1/admin/schemes/discovery-feeds")
def list_scheme_discovery_feeds(user: Any = Depends(admin_user)) -> dict[str, Any]:
    from backend.scheme_feed_discovery import list_discovery_feeds

    return list_discovery_feeds()


@app.post("/api/v1/admin/schemes/discovery-feeds", status_code=201)
def create_scheme_discovery_feed(
    payload: SchemeDiscoveryFeedInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    from backend.scheme_feed_discovery import add_discovery_feed

    try:
        feed = add_discovery_feed(payload.name, payload.feed_url)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="This official feed is already configured") from error
    record_audit(user["id"], "create", "scheme_discovery_feed", feed["id"], {}, feed)
    return feed


@app.delete("/api/v1/admin/schemes/discovery-feeds/{feed_id}")
def delete_scheme_discovery_feed(
    feed_id: str,
    user: Any = Depends(admin_user),
) -> dict[str, str]:
    from backend.scheme_feed_discovery import remove_discovery_feed

    if not remove_discovery_feed(feed_id):
        raise HTTPException(status_code=404, detail="Official feed not found")
    record_audit(user["id"], "delete", "scheme_discovery_feed", feed_id, {}, {})
    return {"status": "deleted", "message": "Official feed removed. Existing draft candidates were kept."}


@app.post("/api/v1/admin/schemes/discover-from-feeds")
def run_scheme_discovery(user: Any = Depends(admin_user)) -> dict[str, Any]:
    from backend.scheme_feed_discovery import scan_discovery_feeds

    try:
        result = scan_discovery_feeds()
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    record_audit(
        user["id"],
        "discover",
        "scheme_discovery_feeds",
        "all",
        {},
        {
            "feeds_checked": result["feeds_checked"],
            "matched": result["matched"],
            "imported": result["imported"],
            "skipped": result["skipped"],
            "errors": result["errors"],
        },
    )
    return result


@app.get("/api/v1/admin/audit-logs")
def list_audit_logs(limit: int = Query(default=25, ge=1, le=200), user: Any = Depends(admin_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            """
            SELECT al.id, al.action_type, al.entity_type, al.entity_id,
                   al.before_data, al.after_data, al.created_at,
                   u.full_name AS actor_name
            FROM audit_logs al
            LEFT JOIN users u ON u.id = al.actor_user_id
            ORDER BY al.created_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        items = []
        for record in records:
            item = dict(record)
            for key in ("before_data", "after_data"):
                value = item.get(key)
                if value in (None, ""):
                    item[key] = {}
                else:
                    try:
                        item[key] = json.loads(value)
                    except (TypeError, json.JSONDecodeError):
                        item[key] = {}
            items.append(item)
        return {"items": items, "total": len(items)}


@app.post("/api/v1/admin/schemes", status_code=201)
def create_scheme(payload: SchemeInput, user: Any = Depends(admin_user)) -> dict[str, Any]:
    scheme = validate_scheme_input(payload)
    scheme_id = re.sub(r"[^a-z0-9]+", "-", payload.name.lower()).strip("-")[:70]
    if not scheme_id:
        raise HTTPException(status_code=422, detail="Scheme name must contain letters or numbers")
    with connect_db() as db:
        try:
            result = insert_scheme_record(db, scheme_id, scheme, "manual")
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="A scheme with this name already exists") from error
    record_audit(user["id"], "create", "scheme", scheme_id, {}, result)
    _scheme_cache.clear()
    return result


@app.post("/api/v1/admin/schemes/import", status_code=201)
def import_scheme_dataset(
    payload: SchemeImportInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    prepared: list[tuple[str, dict[str, Any]]] = []
    for item in payload.items:
        scheme = validate_scheme_input(item)
        scheme_id = item.id or re.sub(r"[^a-z0-9]+", "-", item.name.lower()).strip("-")[:70]
        if not scheme_id:
            raise HTTPException(status_code=422, detail="Scheme name must contain letters or numbers")
        prepared.append((scheme_id, scheme))

    scheme_ids = [scheme_id for scheme_id, _ in prepared]
    if len(set(scheme_ids)) != len(scheme_ids):
        raise HTTPException(status_code=422, detail="Dataset contains duplicate scheme IDs")
    with connect_db() as db:
        placeholders = ", ".join("?" for _ in scheme_ids)
        existing = db.execute(
            f"SELECT id FROM schemes WHERE id IN ({placeholders})",
            tuple(scheme_ids),
        ).fetchall()
        existing_ids = {record["id"] for record in existing}
        skipped_ids = [scheme_id for scheme_id in scheme_ids if scheme_id in existing_ids]
        new_records = [
            (scheme_id, scheme)
            for scheme_id, scheme in prepared
            if scheme_id not in existing_ids
        ]
        if not new_records:
            return {
                "imported": 0,
                "skipped": len(skipped_ids),
                "skipped_ids": skipped_ids,
                "items": [],
                "message": "No new schemes found; existing records were left unchanged.",
            }
        try:
            imported = [
                insert_scheme_record(db, scheme_id, scheme, "dataset_import")
                for scheme_id, scheme in new_records
            ]
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="A scheme in this dataset already exists") from error

    record_audit(
        user["id"],
        "import",
        "scheme_dataset",
        str(len(imported)),
        {},
        {"scheme_ids": scheme_ids, "status": "draft"},
    )
    _scheme_cache.clear()
    return {
        "imported": len(imported),
        "skipped": len(skipped_ids),
        "skipped_ids": skipped_ids,
        "items": imported,
        "message": "Dataset entries were added as drafts and require administrator review.",
    }


@app.put("/api/v1/admin/schemes/{scheme_id}")
def replace_scheme(
    scheme_id: str,
    payload: SchemeInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    scheme = validate_scheme_input(payload)
    columns = [
        "name", "department", "category", "summary", "benefit", "max_income",
        "min_age", "max_age", "states", "categories", "genders", "documents",
        "deadline", "featured", "source_url", "application_status",
        "window_notes", "eligibility_notes", "is_sample_data",
    ]
    with connect_db() as db:
        existing = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Scheme not found")
        before = scheme_dict(existing)
        try:
            db.execute(
                f"UPDATE schemes SET {', '.join(f'{column} = ?' for column in columns)}, "
                "status = 'draft', approval_notes = 'Updated scheme requires a fresh review.', "
                "approved_by = NULL, approved_at = NULL, last_verified_at = '' WHERE id = ?",
                tuple(scheme[column] for column in columns) + (scheme_id,),
            )
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="A scheme with this name already exists") from error
        row = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        result = scheme_dict(row)
    record_audit(user["id"], "update", "scheme", scheme_id, before, result)
    _scheme_cache.clear()
    return result


@app.post("/api/v1/admin/schemes/{scheme_id}/review")
def review_scheme(scheme_id: str, payload: ReviewInput, user: Any = Depends(admin_user)) -> dict[str, Any]:
    with connect_db() as db:
        existing = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Scheme not found")
        before = scheme_dict(existing)
        status_map = {"approve": "published", "reject": "rejected", "publish": "published", "deactivate": "inactive"}
        next_status = status_map[payload.action]
        if next_status == "published" and existing["catalog_source"] == "official_feed":
            documents = json.loads(existing["documents"] or "[]")
            incomplete = (
                existing["department"] == "Verify department on official source"
                or existing["benefit"] == "Verify benefit on official source"
                or any(document == "Verify required documents on official source" for document in documents)
                or "eligibility criteria were not extracted" in existing["eligibility_notes"].lower()
            )
            if incomplete:
                raise HTTPException(
                    status_code=409,
                    detail="Complete and verify the department, benefit, eligibility notes, and document checklist before publishing this feed candidate.",
                )
        verified_at = (
            datetime.now(timezone.utc).date().isoformat()
            if next_status == "published"
            else existing["last_verified_at"]
        )
        db.execute(
            """UPDATE schemes SET status = ?, approval_notes = ?, approved_by = ?, approved_at = ?,
            last_verified_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
            (
                next_status,
                payload.notes,
                user["id"],
                datetime.now(timezone.utc).isoformat(),
                verified_at,
                scheme_id,
            ),
        )
        if next_status == "published":
            db.execute(
                "UPDATE scheme_source_checks SET changed_at = NULL WHERE scheme_id = ?",
                (scheme_id,),
            )
        row = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        result = scheme_dict(row)
    record_audit(user["id"], payload.action, "scheme", scheme_id, before, result)
    _scheme_cache.clear()
    return result


@app.delete("/api/v1/admin/schemes/{scheme_id}")
def delete_scheme(scheme_id: str, user: Any = Depends(admin_user)) -> dict[str, str]:
    was_published = False
    with connect_db() as db:
        existing = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Scheme not found")
        before = scheme_dict(existing)
        if existing["status"] == "published":
            db.execute(
                "UPDATE schemes SET status = 'inactive', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (scheme_id,),
            )
            was_published = True
        else:
            db.execute("SAVEPOINT delete_scheme")
            try:
                db.execute("DELETE FROM schemes WHERE id = ?", (scheme_id,))
                db.execute("RELEASE SAVEPOINT delete_scheme")
            except INTEGRITY_ERRORS:
                db.execute("ROLLBACK TO SAVEPOINT delete_scheme")
                db.execute("RELEASE SAVEPOINT delete_scheme")
                db.execute(
                    "UPDATE schemes SET status = 'inactive', updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (scheme_id,),
                )
                was_published = True
    record_audit(user["id"], "deactivate" if was_published else "delete", "scheme", scheme_id, before, {})
    _scheme_cache.clear()
    if was_published:
        return {
            "status": "inactive",
            "message": "Scheme removed from the catalogue. Its record was retained so existing help requests and history remain valid.",
        }
    return {"status": "deleted", "message": "Scheme deleted."}


@app.get("/api/v1/schemes")
def list_schemes(
    response: Response,
    q: str = Query(default="", max_length=120),
    category: str = Query(default="", max_length=50),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=12, ge=1, le=50),
    sort: str = Query(default="featured", pattern="^(featured|name|deadline)$"),
    user: Any = Depends(current_user),
) -> dict[str, Any]:
    with connect_db() as db:
        profile = require_complete_profile(user["id"], db)
    cache_key = f"{q.lower()}|{category.lower()}|{page}|{page_size}|{sort}|{user['role']}"
    now = time.monotonic()
    cached = _scheme_cache.get(cache_key)
    if cached and cached[0] > now:
        rows = cached[1]
    else:
        ordering = {"featured": "featured DESC, name", "name": "LOWER(name)", "deadline": "deadline IS NULL, deadline"}
        conditions = ["status = ?"]
        params: list[Any] = ["published"]
        if q:
            conditions.append("(name LIKE ? OR summary LIKE ? OR department LIKE ?)")
            wildcard = f"%{q}%"
            params.extend([wildcard, wildcard, wildcard])
        if category:
            conditions.append("LOWER(category) = LOWER(?)")
            params.append(category)
        where = f" WHERE {' AND '.join(conditions)}"
        with connect_db() as db:
            records = db.execute(
                f"SELECT * FROM schemes{where} ORDER BY {ordering[sort]} LIMIT 500",
                params,
            ).fetchall()
        rows = [scheme_dict(record) for record in records]
        _scheme_cache[cache_key] = (now + SCHEME_CACHE_TTL, rows)
    enriched = []
    for scheme in rows:
        enriched.append(assessed_scheme(scheme, profile))
    total = len(enriched)
    start = (page - 1) * page_size
    response.headers["Cache-Control"] = "private, no-store"
    return {"items": enriched[start : start + page_size], "page": page, "page_size": page_size, "total": total}


@app.get("/api/v1/schemes/{scheme_id}")
def get_scheme(scheme_id: str, user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        require_complete_profile(user["id"], db)
        row = db.execute("SELECT * FROM schemes WHERE id = ? AND status = 'published'", (scheme_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Scheme not found")
        scheme = scheme_dict(row)
        profile = profile_for(user["id"], db)
        return assessed_scheme(scheme, profile)


@app.get("/api/v1/eligibility")
def eligibility(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        profile = require_complete_profile(user["id"], db)
        schemes = [scheme_dict(row) for row in db.execute("SELECT * FROM schemes WHERE status = 'published' ORDER BY featured DESC, name").fetchall()]
        matches = []
        for scheme in schemes:
            matches.append(assessed_scheme(scheme, profile))
    return {
        "profile_complete": all(profile.get(field) not in (None, "") for field in ("age", "annual_income", "state")),
        "eligible_count": sum(item["eligibility_status"] == "eligible" for item in matches),
        "potential_match_count": sum(item["potential_match"] for item in matches),
        "schemes": matches,
    }


@app.post("/api/v1/assistant/chat")
def assistant_chat(payload: AssistantInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    if not payload.cloud_processing_consent:
        raise HTTPException(
            status_code=428,
            detail="Please consent to send this chat and relevant profile details to Sarvam AI.",
        )
    if not SARVAM_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="The voice and multilingual assistant requires PAHUNCH_SARVAM_API_KEY in the backend environment.",
        )
    with connect_db() as db:
        account = db.execute(
            "SELECT full_name FROM users WHERE id = ?",
            (user["id"],),
        ).fetchone()
        volunteer_application = db.execute(
            "SELECT status FROM volunteer_applications WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        profile = profile_for(user["id"], db)
        schemes = [
            scheme_dict(row)
            for row in db.execute(
                "SELECT * FROM schemes WHERE status = 'published' ORDER BY featured DESC, name LIMIT 30"
            ).fetchall()
        ]
    context = {
        "account_name": account["full_name"],
        "profile": {
            "age": profile.get("age"),
            "annual_income": profile.get("annual_income"),
            "state": profile.get("state") or "",
            "category": profile.get("category") or "",
            "gender": profile.get("gender") or "",
        },
        "volunteer_help_available": user["role"] != "admin"
        and (not volunteer_application or volunteer_application["status"] != "approved"),
        "published_schemes": [
            {
                "name": scheme["name"],
                "summary": scheme["summary"],
                "benefit": scheme["benefit"],
                "documents": scheme["documents"],
                "official_url": scheme["source_url"],
            }
            for scheme in schemes
        ],
    }
    system_message = (
        "You are Pahunch, a careful voice-and-text guide for Indian government schemes. "
        f"Reply in {payload.language} (en=English, hi=Hindi, pa=Punjabi); keep wording simple and conversational. "
        "Use only the supplied profile and published-scheme context; say when something is unknown and direct the user "
        "to the official website for current rules. Never claim eligibility is an official decision. Pahunch cannot "
        "submit applications or access government websites for the user. Never ask for passwords, OTPs, Aadhaar numbers, "
        "bank credentials, or identity-document uploads. If the user shares a secret, tell them not to share it. "
        "Extract profile_updates only from details the user explicitly stated; never infer or overwrite missing details. "
        "Ask the user to confirm changes before saving. Set offer_volunteer_help true only if volunteer_help_available "
        "is true and the user asks about filling an "
        "application/form or appears stuck applying; the reply should ask whether they want an approved volunteer to guide "
        "them. The volunteer may guide only and cannot fill or submit the government application. "
        "Return exactly one JSON object with keys reply (string), profile_updates (object or null with only full_name, "
        "age, annual_income, state, category, gender), and offer_volunteer_help (boolean). Do not include markdown."
    )
    messages = [
        {"role": "system", "content": system_message},
        {"role": "system", "content": f"Trusted Pahunch context: {json.dumps(context, ensure_ascii=False, default=str)}"},
        *[
            {"role": turn.role, "content": turn.text}
            for turn in payload.conversation[-8:]
        ],
        {"role": "user", "content": payload.message},
    ]
    try:
        completion = sarvam.chat_completion(messages, SARVAM_API_KEY)
    except sarvam.SarvamServiceError as error:
        _logger.warning("Sarvam assistant request failed: %s", error)
        raise HTTPException(status_code=502, detail=str(error)) from error
    content = completion.strip()
    if content.startswith("```"):
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.IGNORECASE)
    structured: dict[str, Any] = {}
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            structured = parsed
    except ValueError:
        reply_match = re.search(r'"reply"\s*:\s*("(?:\\.|[^"\\])*")', content, flags=re.DOTALL)
        if reply_match:
            try:
                structured["reply"] = json.loads(reply_match.group(1))
            except ValueError:
                pass

    reply = next(
        (
            structured.get(key)
            for key in ("reply", "answer", "message", "content")
            if isinstance(structured.get(key), str) and structured[key].strip()
        ),
        content,
    )
    raw_updates = structured.get("profile_updates")
    allowed_fields = {"full_name", "age", "annual_income", "state", "category", "gender"}
    updates = (
        {key: value for key, value in raw_updates.items() if key in allowed_fields}
        if isinstance(raw_updates, dict)
        else {}
    )
    profile_updates = None
    if updates:
        try:
            profile_updates = AssistantProfileUpdates.model_validate(updates)
        except ValidationError:
            _logger.warning("Sarvam assistant returned invalid profile suggestions; ignoring them.")
    if "reply" not in structured:
        _logger.warning("Sarvam assistant response was not structured JSON; returning its text without suggestions.")
    result = AssistantResult(
        reply=reply.strip()[:1800],
        profile_updates=profile_updates,
        offer_volunteer_help=structured.get("offer_volunteer_help") is True,
    )
    updates = result.profile_updates.model_dump(exclude_none=True) if result.profile_updates else {}
    return {
        "reply": result.reply,
        "profile_updates": updates or None,
        "offer_volunteer_help": result.offer_volunteer_help,
        "assistant_mode": "Sarvam AI",
    }


@app.post("/api/v1/assistant/transcribe")
async def transcribe_voice(
    request: Request,
    language: str = Query(pattern="^(en|hi|pa)$"),
    consent: bool = Query(default=False),
    user: Any = Depends(current_user),
) -> dict[str, str]:
    if not consent:
        raise HTTPException(
            status_code=428,
            detail="Please consent to send this voice recording to Sarvam AI for transcription.",
        )
    if not SARVAM_API_KEY:
        raise HTTPException(
            status_code=503,
            detail="Voice transcription requires PAHUNCH_SARVAM_API_KEY in the backend environment.",
        )
    audio = await request.body()
    if not audio:
        raise HTTPException(status_code=400, detail="No voice recording was received.")
    if len(audio) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="The voice recording is too large.")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    try:
        transcript = await asyncio.to_thread(
            sarvam.transcribe_audio,
            audio,
            content_type,
            language,
            SARVAM_API_KEY,
        )
    except ValueError as error:
        raise HTTPException(status_code=415, detail=str(error)) from error
    except sarvam.SarvamServiceError as error:
        _logger.warning("Sarvam voice transcription failed: %s", error)
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {"transcript": transcript}
