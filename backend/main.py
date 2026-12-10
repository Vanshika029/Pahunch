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
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, EmailStr, Field, ValidationError, field_validator
from backend import sarvam


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
DB_PATH = Path(os.getenv("PAHUNCH_DB", BASE_DIR / "data" / "pahunch.db"))
FRONTEND_DIST = Path(
    os.getenv("PAHUNCH_FRONTEND_DIST", BASE_DIR.parent / "dist")
).resolve()
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
JWT_SECRET = os.getenv("PAHUNCH_JWT_SECRET", "development-only-change-me")
SARVAM_API_KEY = os.getenv("PAHUNCH_SARVAM_API_KEY", "").strip()
TOKEN_TTL_HOURS = 12
SCHEME_CACHE_TTL = 30
SCHEME_SOURCE_CHECK_INTERVAL_HOURS = int(os.getenv("PAHUNCH_SCHEME_CHECK_INTERVAL_HOURS", "168"))
SCHEME_EXPIRY_CHECK_INTERVAL_SECONDS = 24 * 60 * 60
SCHEME_SOURCE_DEFAULT_INTERVAL_HOURS = 168
SCHEME_REGIONS = (
    ("IN-AP", "Andhra Pradesh", "state"),
    ("IN-AR", "Arunachal Pradesh", "state"),
    ("IN-AS", "Assam", "state"),
    ("IN-BR", "Bihar", "state"),
    ("IN-CT", "Chhattisgarh", "state"),
    ("IN-GA", "Goa", "state"),
    ("IN-GJ", "Gujarat", "state"),
    ("IN-HR", "Haryana", "state"),
    ("IN-HP", "Himachal Pradesh", "state"),
    ("IN-JH", "Jharkhand", "state"),
    ("IN-KA", "Karnataka", "state"),
    ("IN-KL", "Kerala", "state"),
    ("IN-MP", "Madhya Pradesh", "state"),
    ("IN-MH", "Maharashtra", "state"),
    ("IN-MN", "Manipur", "state"),
    ("IN-ML", "Meghalaya", "state"),
    ("IN-MZ", "Mizoram", "state"),
    ("IN-NL", "Nagaland", "state"),
    ("IN-OR", "Odisha", "state"),
    ("IN-PB", "Punjab", "state"),
    ("IN-RJ", "Rajasthan", "state"),
    ("IN-SK", "Sikkim", "state"),
    ("IN-TN", "Tamil Nadu", "state"),
    ("IN-TG", "Telangana", "state"),
    ("IN-TR", "Tripura", "state"),
    ("IN-UP", "Uttar Pradesh", "state"),
    ("IN-UT", "Uttarakhand", "state"),
    ("IN-WB", "West Bengal", "state"),
    ("IN-AN", "Andaman and Nicobar Islands", "ut"),
    ("IN-CH", "Chandigarh", "ut"),
    ("IN-DN", "Dadra and Nagar Haveli and Daman and Diu", "ut"),
    ("IN-DL", "Delhi", "ut"),
    ("IN-JK", "Jammu and Kashmir", "ut"),
    ("IN-LA", "Ladakh", "ut"),
    ("IN-LD", "Lakshadweep", "ut"),
    ("IN-PY", "Puducherry", "ut"),
)
INITIAL_SCHEME_SOURCES = (
    ("india-schemes", "India.gov.in Schemes", "https://www.india.gov.in/my-government/schemes", "central", "IN", "", "General"),
    ("india-services", "National Government Services Portal", "https://services.india.gov.in/", "central", "IN", "", "Government services"),
    ("data-gov-in", "Open Government Data Platform India", "https://www.data.gov.in/", "central", "IN", "", "Open data"),
    ("pm-kisan", "PM-KISAN", "https://pmkisan.gov.in/", "central", "IN", "", "Agriculture"),
    ("pm-jay", "Ayushman Bharat PM-JAY", "https://pmjay.gov.in/", "central", "IN", "", "Healthcare"),
    ("pm-mudra", "PM MUDRA Yojana", "https://www.mudra.org.in/", "central", "IN", "", "Business"),
    ("pm-ujjwala", "Pradhan Mantri Ujjwala Yojana", "https://pmuy.gov.in/", "central", "IN", "", "Social welfare"),
    ("pm-vishwakarma", "PM Vishwakarma", "https://pmvishwakarma.gov.in/", "central", "IN", "", "Livelihoods"),
    ("pm-surya", "PM Surya Ghar", "https://pmsuryaghar.gov.in/", "central", "IN", "", "Energy"),
    ("national-scholarship", "National Scholarship Portal", "https://scholarships.gov.in/", "central", "IN", "", "Education"),
    ("pmay-urban", "PM Awas Yojana Urban", "https://pmay-urban.gov.in/", "central", "IN", "", "Housing"),
    ("punjab-portal", "Punjab Government Portal", "https://punjab.gov.in/", "state", "IN-PB", "Punjab", "General"),
    ("punjab-social-welfare", "Punjab Social Security and Women & Child Development", "https://sswcd.punjab.gov.in/en", "state", "IN-PB", "Punjab", "Social welfare"),
    ("punjab-agriculture", "Punjab Agriculture Department", "https://agri.punjab.gov.in/", "state", "IN-PB", "Punjab", "Agriculture"),
    ("barnala-schemes", "Barnala District Scheme Listing", "https://barnala.gov.in/list-of-punjab-govt-schemes/", "district", "IN-PB", "Barnala", "District administration"),
    ("igod-punjab", "IGOD Punjab Organizations", "https://igod.gov.in/sg/PB/SPMA/organizations", "state", "IN-PB", "Punjab", "Government directory"),
)
SUKANYA_SOURCE_URL = "https://www.indiapost.gov.in/banking-services/savings"
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
_scheme_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_request_counts: dict[str, tuple[int, float]] = {}
_scheme_monitor_stop = threading.Event()
_scheme_monitor_thread: threading.Thread | None = None
_scheme_registry_stop = threading.Event()
_scheme_registry_thread: threading.Thread | None = None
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


class HelpChatConnections:
    def __init__(self) -> None:
        self._connections: dict[int, set[WebSocket]] = {}

    def connect(self, request_id: int, websocket: WebSocket) -> None:
        self._connections.setdefault(request_id, set()).add(websocket)

    def disconnect(self, request_id: int, websocket: WebSocket) -> None:
        connections = self._connections.get(request_id)
        if connections:
            connections.discard(websocket)
            if not connections:
                self._connections.pop(request_id, None)

    async def broadcast(self, request_id: int, message: dict[str, Any]) -> None:
        connections = tuple(self._connections.get(request_id, ()))
        for websocket in connections:
            try:
                await websocket.send_json(message)
            except (RuntimeError, WebSocketDisconnect):
                self.disconnect(request_id, websocket)


help_chat_connections = HelpChatConnections()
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


def ensure_columns(
    db: DatabaseConnection,
    table: str,
    columns: dict[str, str],
) -> set[str]:
    if db.postgres:
        for name, declaration in columns.items():
            db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {name} {declaration}")
        return set(columns)
    existing = {
        column["name"]
        for column in db.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for name, declaration in columns.items():
        if name not in existing:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
    return existing


def seed_scheme_regions(db: DatabaseConnection) -> None:
    db.executemany(
        """INSERT INTO scheme_regions(code, name, region_type)
        VALUES (?, ?, ?) ON CONFLICT(code) DO NOTHING""",
        list(SCHEME_REGIONS),
    )


def seed_initial_scheme_sources(db: DatabaseConnection) -> None:
    from backend.scheme_source_monitor import source_id_for_url

    sources = []
    for source_id, name, url, level, region_code, state, department in INITIAL_SCHEME_SOURCES:
        sources.append({
            "id": source_id,
            "name": name,
            "source_url": url,
            "government_level": level,
            "region_code": region_code,
            "state": state,
            "district": "",
            "department": department,
            "source_type": "webpage",
            "monitoring_interval_hours": 168,
        })
    for source in sources:
        db.execute(
            """INSERT INTO scheme_sources
            (id, name, source_url, government_level, region_code, state, district,
             department, source_type, monitoring_interval_hours, active, reliability_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'unverified')
            ON CONFLICT(source_url) DO NOTHING""",
            tuple(source[key] for key in (
                "id", "name", "source_url", "government_level", "region_code",
                "state", "district", "department", "source_type",
                "monitoring_interval_hours",
            )),
        )
    for record in db.execute(
        """SELECT id, name, source_url, states, status, department FROM schemes
        WHERE source_url IS NOT NULL AND source_url <> ''"""
    ).fetchall():
        source_url = record["source_url"]
        state = ""
        region = "IN"
        government_level = "central"
        try:
            regions = json.loads(record["states"] or "[]")
        except (TypeError, json.JSONDecodeError):
            regions = []
        if regions:
            state = str(regions[0])
            region = next(
                (code for code, name, _ in SCHEME_REGIONS if name.casefold() == state.casefold()),
                "",
            )
            government_level = "ut" if region in {code for code, _, kind in SCHEME_REGIONS if kind == "ut"} else "state"
        source_id = source_id_for_url(source_url)
        source_type = "pdf" if source_url.casefold().endswith(".pdf") else "webpage"
        db.execute(
            """INSERT INTO scheme_sources
            (id, name, source_url, government_level, region_code, state, department,
             source_type, monitoring_interval_hours, active, reliability_status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'unverified')
            ON CONFLICT(source_url) DO NOTHING""",
            (
                source_id, f"Scheme source: {record['name']}", source_url, government_level,
                region, state, record["department"], source_type,
                SCHEME_SOURCE_DEFAULT_INTERVAL_HOURS,
            ),
        )
    db.execute(
        """UPDATE scheme_sources SET active = 0, updated_at = CURRENT_TIMESTAMP
        WHERE LOWER(source_type) = 'rss' AND active = 1"""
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
                district TEXT NOT NULL DEFAULT '',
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
                min_income INTEGER,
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
                government_level TEXT NOT NULL DEFAULT 'central',
                applicability_scope TEXT NOT NULL DEFAULT 'national',
                region_code TEXT NOT NULL DEFAULT '',
                districts TEXT NOT NULL DEFAULT '[]',
                objectives TEXT NOT NULL DEFAULT '',
                eligibility_criteria TEXT NOT NULL DEFAULT '',
                beneficiary_categories TEXT NOT NULL DEFAULT '[]',
                occupation_restrictions TEXT NOT NULL DEFAULT '[]',
                application_procedure TEXT NOT NULL DEFAULT '',
                application_start_date TEXT,
                application_deadline TEXT,
                scheme_valid_from TEXT,
                scheme_valid_until TEXT,
                source_publication_date TEXT,
                last_updated_at TEXT,
                lifecycle_status TEXT NOT NULL DEFAULT 'pending_approval',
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
                state TEXT NOT NULL DEFAULT '',
                last_checked_at TEXT,
                last_error TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS scheme_regions (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                region_type TEXT NOT NULL CHECK(region_type IN ('state','ut')),
                parent_code TEXT NOT NULL DEFAULT 'IN',
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS scheme_sources (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                source_url TEXT NOT NULL UNIQUE,
                government_level TEXT NOT NULL DEFAULT 'central',
                region_code TEXT NOT NULL DEFAULT 'IN',
                state TEXT NOT NULL DEFAULT '',
                district TEXT NOT NULL DEFAULT '',
                department TEXT NOT NULL DEFAULT '',
                source_type TEXT NOT NULL DEFAULT 'webpage',
                monitoring_interval_hours INTEGER NOT NULL DEFAULT 168,
                active INTEGER NOT NULL DEFAULT 1,
                reliability_status TEXT NOT NULL DEFAULT 'unverified',
                last_checked_at TEXT,
                last_successful_scan TEXT,
                last_discovered_update TEXT,
                last_error TEXT NOT NULL DEFAULT '',
                etag TEXT NOT NULL DEFAULT '',
                last_modified TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL DEFAULT '',
                retry_after TEXT,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS source_scan_logs (
                id {integer_primary_key},
                source_id TEXT REFERENCES scheme_sources(id) ON DELETE SET NULL,
                source_url TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                status TEXT NOT NULL,
                http_status INTEGER,
                documents_found INTEGER NOT NULL DEFAULT 0,
                candidates_found INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                details TEXT NOT NULL DEFAULT '{{}}'
            );
            CREATE TABLE IF NOT EXISTS scheme_discovery_candidates (
                id TEXT PRIMARY KEY,
                candidate_type TEXT NOT NULL DEFAULT 'new_scheme',
                scheme_id TEXT REFERENCES schemes(id) ON DELETE SET NULL,
                source_id TEXT REFERENCES scheme_sources(id) ON DELETE SET NULL,
                source_url TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                extracted_data TEXT NOT NULL DEFAULT '{{}}',
                previous_data TEXT NOT NULL DEFAULT '{{}}',
                changed_fields TEXT NOT NULL DEFAULT '[]',
                evidence TEXT NOT NULL DEFAULT '{{}}',
                confidence REAL,
                duplicate_of TEXT REFERENCES schemes(id) ON DELETE SET NULL,
                first_discovered_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                reviewed_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                reviewed_at TEXT,
                review_notes TEXT NOT NULL DEFAULT '',
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS scheme_versions (
                id {integer_primary_key},
                scheme_id TEXT NOT NULL REFERENCES schemes(id) ON DELETE RESTRICT,
                version_number INTEGER NOT NULL,
                scheme_data TEXT NOT NULL,
                source_id TEXT REFERENCES scheme_sources(id) ON DELETE SET NULL,
                source_url TEXT NOT NULL DEFAULT '',
                approved_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(scheme_id, version_number)
            );
            CREATE TABLE IF NOT EXISTS scheme_change_logs (
                id {integer_primary_key},
                candidate_id TEXT NOT NULL REFERENCES scheme_discovery_candidates(id) ON DELETE RESTRICT,
                scheme_id TEXT NOT NULL REFERENCES schemes(id) ON DELETE RESTRICT,
                old_values TEXT NOT NULL,
                new_values TEXT NOT NULL,
                changed_fields TEXT NOT NULL,
                evidence TEXT NOT NULL,
                decision TEXT NOT NULL DEFAULT 'pending',
                decided_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                decided_at TEXT,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS scheme_approval_history (
                id {integer_primary_key},
                candidate_id TEXT REFERENCES scheme_discovery_candidates(id) ON DELETE RESTRICT,
                scheme_id TEXT REFERENCES schemes(id) ON DELETE RESTRICT,
                actor_user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                action TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                before_data TEXT NOT NULL DEFAULT '{{}}',
                after_data TEXT NOT NULL DEFAULT '{{}}',
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS scheme_job_locks (
                job_name TEXT PRIMARY KEY,
                lock_owner TEXT,
                lock_expires_at TEXT
            );
            CREATE TABLE IF NOT EXISTS scheme_source_check_runs (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                started_at TEXT NOT NULL,
                completed_at TEXT,
                checked INTEGER NOT NULL DEFAULT 0,
                errors INTEGER NOT NULL DEFAULT 0,
                candidates INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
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
                help_topic TEXT NOT NULL DEFAULT 'other' CHECK(help_topic IN ('scheme_information','documents','portal_navigation','other')),
                preferred_language TEXT NOT NULL DEFAULT 'en' CHECK(preferred_language IN ('en','hi','pa')),
                message TEXT NOT NULL DEFAULT '',
                contact_consent INTEGER NOT NULL DEFAULT 0 CHECK(contact_consent IN (0, 1)),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','claimed','completed','cancelled')),
                claimed_by {'BIGINT' if DATABASE_URL else 'INTEGER'} REFERENCES users(id) ON DELETE SET NULL,
                feedback_rating INTEGER CHECK(feedback_rating IS NULL OR feedback_rating BETWEEN 1 AND 5),
                feedback_comment TEXT NOT NULL DEFAULT '',
                feedback_at TIMESTAMP WITHOUT TIME ZONE,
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
            CREATE INDEX IF NOT EXISTS idx_scheme_sources_active ON scheme_sources(active, last_checked_at);
            CREATE INDEX IF NOT EXISTS idx_source_scan_logs_source ON source_scan_logs(source_id, started_at);
            CREATE INDEX IF NOT EXISTS idx_discovery_candidates_status ON scheme_discovery_candidates(status, candidate_type, created_at);
            CREATE INDEX IF NOT EXISTS idx_scheme_change_logs_scheme ON scheme_change_logs(scheme_id, decision);
            CREATE INDEX IF NOT EXISTS idx_scheme_versions_scheme ON scheme_versions(scheme_id, version_number);
        """
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)
        if DATABASE_URL:
            db.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS help_topic TEXT NOT NULL DEFAULT 'other'")
            db.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS preferred_language TEXT NOT NULL DEFAULT 'en'")
            db.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS feedback_rating INTEGER")
            db.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS feedback_comment TEXT NOT NULL DEFAULT ''")
            db.execute("ALTER TABLE help_requests ADD COLUMN IF NOT EXISTS feedback_at TIMESTAMP WITHOUT TIME ZONE")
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
            db.execute("ALTER TABLE scheme_discovery_feeds ADD COLUMN IF NOT EXISTS state TEXT NOT NULL DEFAULT ''")
        else:
            help_request_columns = {
                column["name"]
                for column in db.execute("PRAGMA table_info(help_requests)").fetchall()
            }
            if "help_topic" not in help_request_columns:
                db.execute("ALTER TABLE help_requests ADD COLUMN help_topic TEXT NOT NULL DEFAULT 'other'")
            if "preferred_language" not in help_request_columns:
                db.execute("ALTER TABLE help_requests ADD COLUMN preferred_language TEXT NOT NULL DEFAULT 'en'")
            if "feedback_rating" not in help_request_columns:
                db.execute("ALTER TABLE help_requests ADD COLUMN feedback_rating INTEGER")
            if "feedback_comment" not in help_request_columns:
                db.execute("ALTER TABLE help_requests ADD COLUMN feedback_comment TEXT NOT NULL DEFAULT ''")
            if "feedback_at" not in help_request_columns:
                db.execute("ALTER TABLE help_requests ADD COLUMN feedback_at TIMESTAMP")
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
            feed_columns = {
                column["name"]
                for column in db.execute("PRAGMA table_info(scheme_discovery_feeds)").fetchall()
            }
            if "state" not in feed_columns:
                db.execute("ALTER TABLE scheme_discovery_feeds ADD COLUMN state TEXT NOT NULL DEFAULT ''")
        ensure_columns(db, "profiles", {
            "district": "TEXT NOT NULL DEFAULT ''",
        })
        ensure_columns(db, "schemes", {
            "government_level": "TEXT NOT NULL DEFAULT 'central'",
            "min_income": "INTEGER",
            "applicability_scope": "TEXT NOT NULL DEFAULT 'national'",
            "region_code": "TEXT NOT NULL DEFAULT ''",
            "districts": "TEXT NOT NULL DEFAULT '[]'",
            "objectives": "TEXT NOT NULL DEFAULT ''",
            "eligibility_criteria": "TEXT NOT NULL DEFAULT ''",
            "beneficiary_categories": "TEXT NOT NULL DEFAULT '[]'",
            "occupation_restrictions": "TEXT NOT NULL DEFAULT '[]'",
            "application_procedure": "TEXT NOT NULL DEFAULT ''",
            "application_start_date": "TEXT",
            "application_deadline": "TEXT",
            "scheme_valid_from": "TEXT",
            "scheme_valid_until": "TEXT",
            "source_publication_date": "TEXT",
            "last_updated_at": "TEXT",
            "lifecycle_status": "TEXT NOT NULL DEFAULT 'pending_approval'",
        })
        db.execute(
            """UPDATE schemes SET application_deadline = deadline
            WHERE application_deadline IS NULL AND deadline IS NOT NULL"""
        )
        db.execute(
            """UPDATE schemes SET lifecycle_status = CASE
                WHEN status = 'published' THEN 'active'
                WHEN status = 'inactive' THEN 'archived'
                WHEN status = 'rejected' THEN 'rejected'
                ELSE 'pending_approval' END
            WHERE lifecycle_status IS NULL OR lifecycle_status = ''
                OR (lifecycle_status = 'pending_approval' AND status = 'published')"""
        )
        db.execute(
            """UPDATE schemes SET applicability_scope = 'state', government_level = 'state'
            WHERE states IS NOT NULL AND states NOT IN ('', '[]')
                AND applicability_scope = 'national'"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_schemes_status ON schemes(status)")
        db.executemany(
            "UPDATE schemes SET source_url = ? WHERE id = ? AND (source_url IS NULL OR source_url = '')",
            [
                ("https://pmkisan.gov.in/", "pm-kisan"),
                ("https://pmjay.gov.in/", "ayushman-bharat"),
                ("https://pmay-urban.gov.in/", "pm-awas-urban"),
                (SUKANYA_SOURCE_URL, "sukanya-samriddhi"),
                ("https://scholarships.gov.in/", "national-scholarship"),
                ("https://www.mudra.org.in/", "pm-mudra"),
            ],
        )
        db.execute(
            """UPDATE schemes SET source_url = ?
            WHERE id = 'sukanya-samriddhi' AND source_url = 'https://www.indiapost.gov.in/'""",
            (SUKANYA_SOURCE_URL,),
        )
        replacement_source = db.execute(
            "SELECT id FROM scheme_sources WHERE source_url = ?",
            (SUKANYA_SOURCE_URL,),
        ).fetchone()
        if replacement_source:
            db.execute(
                """UPDATE scheme_sources SET active = 0, updated_at = CURRENT_TIMESTAMP
                WHERE source_url = 'https://www.indiapost.gov.in/'
                AND name = 'Scheme source: Sukanya Samriddhi Yojana'""",
            )
        else:
            db.execute(
                """UPDATE scheme_sources SET source_url = ?, last_checked_at = NULL,
                last_successful_scan = NULL, last_discovered_update = NULL, last_error = '',
                etag = '', last_modified = '', content_hash = '', retry_after = NULL,
                reliability_status = 'unverified', updated_at = CURRENT_TIMESTAMP
                WHERE source_url = 'https://www.indiapost.gov.in/'
                AND name = 'Scheme source: Sukanya Samriddhi Yojana'""",
                (SUKANYA_SOURCE_URL,),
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
                     None, 0, SUKANYA_SOURCE_URL, "", 1, "draft"),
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
        seed_scheme_regions(db)
        seed_initial_scheme_sources(db)
        db.execute(
            "INSERT INTO schema_migrations(version) VALUES (?) ON CONFLICT(version) DO NOTHING",
            (1,),
        )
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
        application_expired = db.execute(
            """SELECT id FROM schemes WHERE status = 'published'
            AND COALESCE(application_deadline, deadline) IS NOT NULL
            AND COALESCE(application_deadline, deadline) < ?""",
            (current_date,),
        ).fetchall()
        validity_expired = db.execute(
            """SELECT id FROM schemes WHERE status = 'published'
            AND scheme_valid_until IS NOT NULL AND scheme_valid_until < ?""",
            (current_date,),
        ).fetchall()
        db.execute(
            """UPDATE schemes SET application_status = 'closed',
            lifecycle_status = CASE WHEN lifecycle_status = 'active'
                THEN 'application_closed' ELSE lifecycle_status END,
            updated_at = CURRENT_TIMESTAMP
            WHERE status = 'published'
            AND COALESCE(application_deadline, deadline) IS NOT NULL
            AND COALESCE(application_deadline, deadline) < ?
            AND application_status <> 'closed'""",
            (current_date,),
        )
        db.execute(
            """UPDATE schemes SET status = 'inactive', lifecycle_status = 'expired',
            updated_at = CURRENT_TIMESTAMP
            WHERE status = 'published' AND scheme_valid_until IS NOT NULL
            AND scheme_valid_until < ?""",
            (current_date,),
        )
    changed_ids = {row["id"] for row in application_expired}
    changed_ids.update(row["id"] for row in validity_expired)
    if changed_ids:
        _scheme_cache.clear()
        _logger.info(
            "Closed expired application windows and archived expired schemes for %d records",
            len(changed_ids),
        )
    return len(changed_ids)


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
        _scheme_registry_stop.clear()
        global _scheme_registry_thread
        _scheme_registry_thread = threading.Thread(
            target=_run_registered_scheme_source_scheduler,
            name="pahunch-registered-scheme-source-scheduler",
            daemon=True,
        )
        _scheme_registry_thread.start()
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
                "Scheduled legacy scheme source check completed: %d checked, %d changed, %d errors",
                result["checked"],
                result["changed"],
                result["errors"],
            )
        if _scheme_monitor_stop.wait(SCHEME_SOURCE_CHECK_INTERVAL_HOURS * 3600):
            return


def _run_registered_scheme_source_scheduler() -> None:
    if _scheme_registry_stop.wait(60):
        return
    from backend.scheme_source_monitor import SourceCheckBusy, scan_registered_sources

    while not _scheme_registry_stop.is_set():
        try:
            result = scan_registered_sources()
        except SourceCheckBusy:
            _logger.info("Skipped registered scheme source scan because another worker owns the scan lock")
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Registered scheme source scan could not update the database")
        else:
            _logger.info(
                "Registered scheme source scan completed: %d sources, %d candidates, %d errors",
                result["checked"],
                result["candidates"],
                result["errors"],
            )
        if _scheme_registry_stop.wait(min(1, SCHEME_SOURCE_CHECK_INTERVAL_HOURS) * 3600):
            return


@app.on_event("shutdown")
def stop_scheme_source_monitor() -> None:
    _scheme_monitor_stop.set()
    if _scheme_monitor_thread:
        _scheme_monitor_thread.join(timeout=2)


@app.on_event("shutdown")
def stop_scheme_registry_scheduler() -> None:
    _scheme_registry_stop.set()
    if _scheme_registry_thread:
        _scheme_registry_thread.join(timeout=2)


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
        return {
            "age": None,
            "annual_income": None,
            "state": "",
            "district": "",
            "category": "",
            "gender": "",
        }
    profile = dict(row)
    profile.setdefault("district", "")
    return profile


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
    for field in (
        "states",
        "districts",
        "categories",
        "genders",
        "documents",
        "beneficiary_categories",
        "occupation_restrictions",
    ):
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
    scheme["government_level"] = scheme.get("government_level", "central")
    scheme["applicability_scope"] = scheme.get("applicability_scope", "national")
    scheme["region_code"] = scheme.get("region_code", "")
    scheme["objectives"] = scheme.get("objectives", "")
    scheme["eligibility_criteria"] = scheme.get("eligibility_criteria", "")
    scheme["application_procedure"] = scheme.get("application_procedure", "")
    scheme["lifecycle_status"] = scheme.get(
        "lifecycle_status",
        "active" if scheme["status"] == "published" else "pending_approval",
    )
    scheme["application_deadline"] = scheme.get("application_deadline") or scheme.get("deadline")
    return scheme


def normalized_state_name(state: str | None) -> str:
    value = (state or "").strip().casefold()
    if value == "pb":
        return "punjab"
    for code, name, _region_type in SCHEME_REGIONS:
        if value in {code.casefold(), code.removeprefix("IN-").casefold(), name.casefold()}:
            return name.casefold()
    return value


def scheme_available_in_state(
    scheme: dict[str, Any],
    state: str | None,
    district: str | None = None,
) -> bool:
    states = scheme.get("states") or []
    if states and not any(
        normalized_state_name(str(scheme_state)) == normalized_state_name(state)
        for scheme_state in states
    ):
        return False
    districts = scheme.get("districts") or []
    return not districts or any(
        str(scheme_district).strip().casefold() == (district or "").strip().casefold()
        for scheme_district in districts
    )


def record_audit(actor_user_id: int | None, action_type: str, entity_type: str, entity_id: str, before_data: dict[str, Any] | None = None, after_data: dict[str, Any] | None = None) -> None:
    with connect_db() as db:
        db.execute(
            "INSERT INTO audit_logs(actor_user_id, action_type, entity_type, entity_id, before_data, after_data) VALUES (?, ?, ?, ?, ?, ?)",
            (
                actor_user_id,
                action_type,
                entity_type,
                entity_id,
                json.dumps(before_data or {}, default=str),
                json.dumps(after_data or {}, default=str),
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
    if scheme.get("min_income") is not None or scheme["max_income"] is not None:
        if profile["annual_income"] is None:
            reasons.append("Add your annual household income to check this scheme's criteria.")
        elif scheme.get("min_income") is not None and profile["annual_income"] < scheme["min_income"]:
            reasons.append(f"Annual household income must be at least ₹{scheme['min_income']:,}.")
        elif scheme["max_income"] is not None and profile["annual_income"] > scheme["max_income"]:
            reasons.append(f"Annual household income must be ₹{scheme['max_income']:,} or less.")
    if scheme["states"] or scheme.get("districts"):
        if not profile["state"]:
            reasons.append("Add your state to check this scheme's criteria.")
        elif not scheme_available_in_state(scheme, profile["state"], profile.get("district")):
            reasons.append("This scheme is not available in your region.")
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
        for field in (
            "min_age", "max_age", "min_income", "max_income", "states", "districts",
            "categories", "genders",
        )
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
        and (scheme.get("min_income") is not None or scheme.get("max_income") is not None)
        and (scheme.get("min_income") is None or income >= scheme["min_income"])
        and (scheme.get("max_income") is None or income <= scheme["max_income"])
    ):
        matches.append("annual_income")
    if (
        profile.get("state")
        and (scheme.get("states") or scheme.get("districts"))
        and scheme_available_in_state(scheme, profile["state"], profile.get("district"))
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
        for field in (
            "min_age", "max_age", "min_income", "max_income", "states", "districts",
            "categories", "genders",
        )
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
    district: str = Field(default="", max_length=100)
    category: str = Field(default="", max_length=40)
    gender: str = Field(default="", max_length=30)


class ProfilePatchInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    age: int | None = Field(default=None, ge=0, le=120)
    annual_income: int | None = Field(default=None, ge=0, le=100_000_000)
    state: str | None = Field(default=None, min_length=2, max_length=80)
    district: str | None = Field(default=None, max_length=100)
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
    district: str | None = Field(default=None, max_length=100)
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
    model_config = ConfigDict(str_strip_whitespace=True)
    scheme_id: str = Field(min_length=1, max_length=100)
    help_topic: str = Field(pattern=r"^(scheme_information|documents|portal_navigation|other)$")
    preferred_language: str = Field(pattern=r"^(en|hi|pa)$")
    message: str = Field(min_length=5, max_length=1000)
    contact_consent: bool


class HelpRequestFeedbackInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    rating: int = Field(ge=1, le=5)
    comment: str = Field(default="", max_length=500)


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
    min_income: int | None = Field(default=None, ge=0, le=100_000_000)
    max_income: int | None = Field(default=None, ge=0, le=100_000_000)
    min_age: int | None = Field(default=None, ge=0, le=120)
    max_age: int | None = Field(default=None, ge=0, le=120)
    states: list[str] = Field(default_factory=list, max_length=40)
    districts: list[str] = Field(default_factory=list, max_length=400)
    categories: list[str] = Field(default_factory=list, max_length=10)
    genders: list[str] = Field(default_factory=list, max_length=5)
    documents: list[str] = Field(default_factory=list, max_length=20)
    deadline: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    government_level: str = Field(default="central", pattern=r"^(central|state|ut|district|block)$")
    applicability_scope: str = Field(default="national", pattern=r"^(national|state|district|block)$")
    region_code: str = Field(default="IN", max_length=20)
    objectives: str = Field(default="", max_length=2000)
    eligibility_criteria: str = Field(default="", max_length=3000)
    beneficiary_categories: list[str] = Field(default_factory=list, max_length=30)
    occupation_restrictions: list[str] = Field(default_factory=list, max_length=30)
    application_procedure: str = Field(default="", max_length=3000)
    application_start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    application_deadline: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    scheme_valid_from: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    scheme_valid_until: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    source_publication_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    last_updated_at: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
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


class SchemeSourceInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=2, max_length=160)
    source_url: str = Field(min_length=12, max_length=1000)
    government_level: str = Field(pattern=r"^(central|state|ut|district|block)$")
    region_code: str = Field(default="IN", max_length=20)
    state: str = Field(default="", max_length=80)
    district: str = Field(default="", max_length=100)
    department: str = Field(default="", max_length=160)
    source_type: str = Field(pattern=r"^(webpage|pdf|api|sitemap)$")
    monitoring_interval_hours: int = Field(default=168, ge=1, le=720)
    active: bool = True


class SchemeDiscoveryReviewInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    action: str = Field(pattern=r"^(approve|reject)$")
    notes: str = Field(default="", max_length=1000)
    scheme: SchemeInput | None = None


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
    date_fields = (
        "deadline",
        "last_verified_at",
        "application_start_date",
        "application_deadline",
        "scheme_valid_from",
        "scheme_valid_until",
        "source_publication_date",
        "last_updated_at",
    )
    for field_name in date_fields:
        value = getattr(payload, field_name)
        if value:
            try:
                date.fromisoformat(value)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{field_name} must be a valid calendar date") from error
    if payload.min_income is not None and payload.max_income is not None and payload.min_income > payload.max_income:
        raise HTTPException(status_code=422, detail="Minimum income cannot exceed maximum income")
    if payload.application_start_date and payload.application_deadline and (
        payload.application_start_date > payload.application_deadline
    ):
        raise HTTPException(status_code=422, detail="Application start date cannot follow its deadline")
    if payload.scheme_valid_from and payload.scheme_valid_until and (
        payload.scheme_valid_from > payload.scheme_valid_until
    ):
        raise HTTPException(status_code=422, detail="Scheme validity start cannot follow its end")
    if payload.applicability_scope != "national" and not payload.states:
        raise HTTPException(status_code=422, detail="Regional schemes must list applicable states or territories")
    if payload.applicability_scope in {"district", "block"} and (
        not payload.states or not payload.districts
    ):
        raise HTTPException(
            status_code=422,
            detail="District-scoped schemes must list their state and applicable districts",
        )
    return {
        **payload.model_dump(exclude={
            "states", "districts", "categories", "genders", "documents",
            "beneficiary_categories", "occupation_restrictions", "last_verified_at",
            "is_sample_data",
        }),
        "states": json.dumps(payload.states),
        "districts": json.dumps(payload.districts),
        "categories": json.dumps(payload.categories),
        "genders": json.dumps([gender.lower() for gender in payload.genders]),
        "documents": json.dumps(payload.documents),
        "beneficiary_categories": json.dumps(payload.beneficiary_categories),
        "occupation_restrictions": json.dumps(payload.occupation_restrictions),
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
                "Discovered by official web scraping. Verify the source, scheme details, "
                "eligibility, benefit, application dates, documents, and application URL before publishing."
                if catalog_source == "web_scrape"
                else ""
            )
        ),
        "approved_by": None,
        "approved_at": None,
        "catalog_source": catalog_source,
    }
    columns = (
        "id", "name", "department", "category", "summary", "benefit", "min_income",
        "max_income", "min_age", "max_age", "states", "districts", "categories",
        "genders", "documents", "government_level", "applicability_scope",
        "region_code", "objectives", "eligibility_criteria", "beneficiary_categories",
        "occupation_restrictions", "application_procedure", "application_start_date",
        "application_deadline", "scheme_valid_from", "scheme_valid_until",
        "source_publication_date", "last_updated_at",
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


def assign_open_help_requests(db: DatabaseConnection) -> None:
    if db.postgres:
        db.execute(
            "SELECT user_id FROM volunteer_applications ORDER BY user_id FOR UPDATE"
        ).fetchall()

    waiting_requests = db.execute(
        """SELECT id, citizen_user_id FROM help_requests
        WHERE status = 'open' AND claimed_by IS NULL
        ORDER BY created_at, id"""
    ).fetchall()

    for help_request in waiting_requests:
        volunteer = db.execute(
            """SELECT u.id, COUNT(active.id) AS active_requests
            FROM users u
            JOIN volunteer_applications va ON va.user_id = u.id
            LEFT JOIN help_requests active
              ON active.claimed_by = u.id AND active.status = 'claimed'
            WHERE va.status = 'approved' AND u.id <> ?
            GROUP BY u.id
            ORDER BY COUNT(active.id), u.id
            LIMIT 1""",
            (help_request["citizen_user_id"],),
        ).fetchone()
        if not volunteer:
            continue

        db.execute(
            """UPDATE help_requests
            SET status = 'claimed', claimed_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'open' AND claimed_by IS NULL""",
            (volunteer["id"], help_request["id"]),
        )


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
        if payload.action == "approve":
            db.execute(
                "SELECT user_id FROM volunteer_applications ORDER BY user_id FOR UPDATE"
                if db.postgres
                else "SELECT user_id FROM volunteer_applications ORDER BY user_id"
            ).fetchall()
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
            assign_open_help_requests(db)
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
            "SELECT * FROM schemes WHERE id = ? AND status = 'published'",
            (payload.scheme_id,),
        ).fetchone()
        profile = profile_for(user["id"], db)
        if not scheme or not scheme_available_in_state(
            scheme_dict(scheme), profile.get("state"), profile.get("district")
        ):
            raise HTTPException(status_code=404, detail="Published scheme not found")
        created = db.execute(
            """INSERT INTO help_requests(
                citizen_user_id, scheme_id, help_topic, preferred_language, message,
                contact_consent, status, claimed_by
            ) VALUES (?, ?, ?, ?, ?, 1, 'open', NULL) RETURNING id""",
            (
                user["id"], payload.scheme_id, payload.help_topic, payload.preferred_language,
                payload.message,
            ),
        ).fetchone()
        assign_open_help_requests(db)
        result = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.help_topic,
            hr.preferred_language, hr.message, hr.status, hr.contact_consent,
            hr.feedback_rating, hr.feedback_comment, hr.feedback_at,
            hr.created_at, hr.claimed_by, v.full_name AS volunteer_name
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            LEFT JOIN users v ON v.id = hr.claimed_by
            WHERE hr.id = ? AND hr.citizen_user_id = ?""",
            (created["id"], user["id"]),
        ).fetchone()
    record_audit(user["id"], "create", "help_request", str(result["id"]), {}, dict(result))
    response = help_request_dict(result)
    response["assignment_message"] = (
        f"Your request was assigned to {result['volunteer_name']}."
        if result["claimed_by"] is not None
        else "Your request is queued. An approved volunteer will be assigned when one is available."
    )
    return response


@app.get("/api/v1/help-requests/schemes")
def list_help_request_schemes(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        profile = profile_for(user["id"], db)
        records = db.execute(
            "SELECT id, name, category, states FROM schemes WHERE status = 'published' ORDER BY name"
        ).fetchall()
    items = [
        {key: value for key, value in dict(record).items() if key != "states"}
        for record in records
        if scheme_available_in_state(
            scheme_dict(record), profile.get("state"), profile.get("district")
        )
    ]
    return {"items": items, "total": len(items)}


@app.get("/api/v1/help-requests")
def list_citizen_help_requests(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        records = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.help_topic,
            hr.preferred_language, hr.message, hr.status, hr.contact_consent,
            hr.feedback_rating, hr.feedback_comment, hr.feedback_at,
            hr.created_at, hr.claimed_by, v.full_name AS volunteer_name
            FROM help_requests hr JOIN schemes s ON s.id = hr.scheme_id
            LEFT JOIN users v ON v.id = hr.claimed_by
            WHERE hr.citizen_user_id = ? ORDER BY hr.created_at DESC""",
            (user["id"],),
        ).fetchall()
    return {"items": [help_request_dict(row) for row in records], "total": len(records)}


@app.post("/api/v1/help-requests/{request_id}/feedback", status_code=201)
def submit_help_request_feedback(
    request_id: int,
    payload: HelpRequestFeedbackInput,
    user: Any = Depends(current_user),
) -> dict[str, Any]:
    with connect_db() as db:
        updated = db.execute(
            """UPDATE help_requests
            SET feedback_rating = ?, feedback_comment = ?, feedback_at = CURRENT_TIMESTAMP
            WHERE id = ? AND citizen_user_id = ? AND status = 'completed'
            AND feedback_rating IS NULL
            RETURNING id, feedback_rating, feedback_comment, feedback_at""",
            (payload.rating, payload.comment, request_id, user["id"]),
        ).fetchone()
        if not updated:
            existing = db.execute(
                """SELECT status, feedback_rating FROM help_requests
                WHERE id = ? AND citizen_user_id = ?""",
                (request_id, user["id"]),
            ).fetchone()
            if not existing:
                raise HTTPException(status_code=404, detail="Completed help request not found")
            if existing["status"] != "completed":
                raise HTTPException(status_code=409, detail="Feedback is available after the volunteer marks the request complete")
            raise HTTPException(status_code=409, detail="Feedback has already been submitted for this request")
    return dict(updated)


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


@app.websocket("/api/v1/help-requests/{request_id}/chat")
async def help_chat_websocket(websocket: WebSocket, request_id: int) -> None:
    await websocket.accept()
    try:
        auth_message = await asyncio.wait_for(websocket.receive_json(), timeout=10)
        if not isinstance(auth_message, dict) or not isinstance(auth_message.get("token"), str):
            await websocket.close(code=1008, reason="Authentication required")
            return
        claims = decode_token(auth_message["token"])
        user_id = claims.get("sub")
        with connect_db() as db:
            user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not user:
                raise HTTPException(status_code=401, detail="Account no longer exists")
            help_chat_request(request_id, user, db)
            records = db.execute(
                """SELECT hm.id, hm.sender_user_id, u.full_name AS sender_name,
                hm.message, hm.created_at
                FROM help_messages hm JOIN users u ON u.id = hm.sender_user_id
                WHERE hm.help_request_id = ? ORDER BY hm.id DESC LIMIT 200""",
                (request_id,),
            ).fetchall()
        history = [dict(record) for record in reversed(records)]
        for item in history:
            item["created_at"] = utc_timestamp(item["created_at"])
        help_chat_connections.connect(request_id, websocket)
        await websocket.send_json({"type": "ready", "items": history})
        while True:
            await websocket.receive_text()
            await websocket.close(code=1008, reason="Unexpected chat event")
            break
    except asyncio.TimeoutError:
        await websocket.close(code=1008, reason="Authentication timed out")
    except ValueError:
        await websocket.close(code=1008, reason="Invalid authentication message")
    except HTTPException as error:
        await websocket.close(code=1008, reason=error.detail)
    except WebSocketDisconnect:
        pass
    finally:
        help_chat_connections.disconnect(request_id, websocket)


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
async def create_help_message(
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
    await help_chat_connections.broadcast(
        request_id,
        {"type": "message", "item": response},
    )
    return response


@app.get("/api/v1/volunteer/help-requests")
def list_volunteer_help_requests(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        require_approved_volunteer(user, db)
        assign_open_help_requests(db)
        records = db.execute(
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.help_topic,
            hr.preferred_language, hr.message, hr.status,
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
            """SELECT hr.id, hr.scheme_id, s.name AS scheme_name, hr.help_topic,
            hr.preferred_language, hr.message, hr.status,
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
            """INSERT INTO profiles(user_id, age, annual_income, state, district, category, gender, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET age=excluded.age, annual_income=excluded.annual_income,
            state=excluded.state, district=excluded.district, category=excluded.category,
            gender=excluded.gender, updated_at=CURRENT_TIMESTAMP""",
            (
                user["id"], payload.age, payload.annual_income, payload.state,
                payload.district, payload.category, payload.gender,
            ),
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
                """INSERT INTO profiles(user_id, age, annual_income, state, district, category, gender, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id) DO UPDATE SET age=excluded.age,
                annual_income=excluded.annual_income, state=excluded.state,
                district=excluded.district, category=excluded.category,
                gender=excluded.gender, updated_at=CURRENT_TIMESTAMP""",
                (
                    user["id"],
                    profile.get("age"),
                    profile.get("annual_income"),
                    profile.get("state") or "",
                    profile.get("district") or "",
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
            p.age, p.annual_income, p.state, p.district, p.category, p.gender,
            p.updated_at AS profile_updated_at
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


@app.get("/api/v1/admin/scheme-regions")
def list_scheme_regions(user: Any = Depends(admin_user)) -> dict[str, Any]:
    with connect_db() as db:
        rows = db.execute(
            "SELECT code, name, region_type FROM scheme_regions WHERE active = 1 ORDER BY region_type, name"
        ).fetchall()
    return {"items": [dict(row) for row in rows], "total": len(rows)}


@app.get("/api/v1/admin/scheme-sources")
def list_scheme_sources(user: Any = Depends(admin_user)) -> dict[str, Any]:
    from backend.scheme_source_monitor import get_registered_sources

    return get_registered_sources()


@app.get("/api/v1/admin/scheme-discovery-candidates")
def list_scheme_discovery_candidates(
    status: str = Query(default="pending", pattern=r"^(pending|approved|rejected|all)$"),
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    with connect_db() as db:
        params: tuple[Any, ...] = ()
        where = ""
        if status != "all":
            where = "WHERE c.status = ?"
            params = (status,)
        rows = db.execute(
            f"""SELECT c.*, s.name AS source_name, s.government_level AS source_government_level,
            s.region_code AS source_region_code, s.state AS source_state,
            s.district AS source_district, s.department AS source_department,
            sch.name AS scheme_name
            FROM scheme_discovery_candidates c
            LEFT JOIN scheme_sources s ON s.id = c.source_id
            LEFT JOIN schemes sch ON sch.id = c.scheme_id
            {where}
            ORDER BY CASE c.status WHEN 'pending' THEN 0 ELSE 1 END,
                c.first_discovered_at DESC, c.id DESC LIMIT 200""",
            params,
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        for field in ("extracted_data", "previous_data", "changed_fields", "evidence"):
            try:
                item[field] = json.loads(item.get(field) or ("[]" if field == "changed_fields" else "{}"))
            except (TypeError, json.JSONDecodeError):
                item[field] = [] if field == "changed_fields" else {}
        items.append(item)
    return {"items": items, "total": len(items)}


@app.get("/api/v1/admin/scheme-scan-logs")
def list_scheme_scan_logs(
    limit: int = Query(default=50, ge=1, le=200),
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    with connect_db() as db:
        rows = db.execute(
            """SELECT l.id, l.source_id, s.name AS source_name, l.source_url,
            l.started_at, l.completed_at, l.status, l.http_status, l.documents_found,
            l.candidates_found, l.error, l.details
            FROM source_scan_logs l
            LEFT JOIN scheme_sources s ON s.id = l.source_id
            ORDER BY l.started_at DESC, l.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["details"] = json.loads(item.get("details") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["details"] = {}
        items.append(item)
    return {"items": items, "total": len(items)}


@app.get("/api/v1/admin/scheme-monitoring-summary")
def get_scheme_monitoring_summary(user: Any = Depends(admin_user)) -> dict[str, Any]:
    current_date = date.today().isoformat()
    date_plus_30_days = (date.today() + timedelta(days=30)).isoformat()
    with connect_db() as db:
        regions = db.execute(
            """SELECT r.code, r.name, r.region_type,
                COUNT(DISTINCT CASE WHEN ss.active = 1 THEN ss.id END) AS active_sources
            FROM scheme_regions r
            LEFT JOIN scheme_sources ss ON ss.region_code = r.code
            WHERE r.active = 1
            GROUP BY r.code, r.name, r.region_type
            ORDER BY r.region_type, r.name"""
        ).fetchall()
        published_schemes = db.execute(
            "SELECT region_code, states FROM schemes WHERE status = 'published'"
        ).fetchall()
        alerts = db.execute(
            """SELECT id, name, application_status, application_deadline, deadline,
            scheme_valid_until, lifecycle_status
            FROM schemes WHERE status = 'published' AND (
                (COALESCE(application_deadline, deadline) IS NOT NULL
                    AND COALESCE(application_deadline, deadline) < ?
                    AND application_status <> 'closed')
                OR (scheme_valid_until IS NOT NULL AND scheme_valid_until < ?)
                OR (COALESCE(application_deadline, deadline) >= ?
                    AND COALESCE(application_deadline, deadline) <= ?)
            ) ORDER BY COALESCE(application_deadline, deadline), scheme_valid_until, name""",
            (current_date, current_date, current_date, date_plus_30_days),
        ).fetchall()
        pending_lifecycle = db.execute(
            """SELECT id, title, source_url, scheme_id, extracted_data, evidence,
            first_discovered_at
            FROM scheme_discovery_candidates
            WHERE status = 'pending' AND candidate_type = 'lifecycle_alert'
            ORDER BY first_discovered_at DESC LIMIT 50"""
        ).fetchall()
    region_items = []
    for row in regions:
        region = dict(row)
        region_name = region["name"]
        region["published_schemes"] = 0
        for scheme in published_schemes:
            try:
                state_names = json.loads(scheme["states"] or "[]")
            except (TypeError, json.JSONDecodeError):
                state_names = []
            if (
                scheme["region_code"] == region["code"]
                or any(
                    normalized_state_name(str(name)) == normalized_state_name(region_name)
                    for name in state_names
                )
            ):
                region["published_schemes"] += 1
        region_items.append(region)
    lifecycle_alerts = []
    for row in alerts:
        item = dict(row)
        deadline = item.get("application_deadline") or item.get("deadline")
        if item.get("scheme_valid_until") and item["scheme_valid_until"] < current_date:
            item["alert_type"] = "scheme_validity_expired"
        elif deadline and deadline < current_date:
            item["alert_type"] = "application_window_overdue"
        else:
            item["alert_type"] = "application_deadline_approaching"
        lifecycle_alerts.append(item)
    verification_alerts = []
    for row in pending_lifecycle:
        item = dict(row)
        for field in ("extracted_data", "evidence"):
            try:
                item[field] = json.loads(item.get(field) or "{}")
            except (TypeError, json.JSONDecodeError):
                item[field] = {}
        verification_alerts.append(item)
    return {
        "regions": region_items,
        "regional_coverage": {
            "states_and_uts": len(region_items),
            "active_sources": sum(row["active_sources"] for row in region_items),
            "published_regional_schemes": sum(row["published_schemes"] for row in region_items),
        },
        "lifecycle_alerts": lifecycle_alerts,
        "verification_alerts": verification_alerts,
    }


@app.post("/api/v1/admin/scheme-discovery-candidates/{candidate_id}/review")
def review_discovery_candidate(
    candidate_id: str,
    payload: SchemeDiscoveryReviewInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    from backend.scheme_source_monitor import _EXTRACTION_TO_SCHEME_FIELD, _validate_source_url

    before_data: dict[str, Any] = {}
    after_data: dict[str, Any] = {}
    applied_scheme_id: str | None = None
    with connect_db() as db:
        candidate_row = db.execute(
            "SELECT * FROM scheme_discovery_candidates WHERE id = ?",
            (candidate_id,),
        ).fetchone()
        if not candidate_row:
            raise HTTPException(status_code=404, detail="Discovery candidate not found")
        candidate = dict(candidate_row)
        if candidate["status"] != "pending":
            raise HTTPException(status_code=409, detail="Discovery candidate has already been reviewed")
        try:
            extracted = json.loads(candidate["extracted_data"] or "{}")
            evidence = json.loads(candidate["evidence"] or "{}")
            changed_fields = json.loads(candidate["changed_fields"] or "[]")
        except (TypeError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=500, detail="Candidate data could not be decoded") from error

        before_data = {
            "candidate_type": candidate["candidate_type"],
            "status": candidate["status"],
            "scheme_id": candidate["scheme_id"],
            "extracted_data": extracted,
        }
        if payload.action == "reject":
            db.execute(
                """UPDATE scheme_discovery_candidates SET status = 'rejected',
                reviewed_by = ?, reviewed_at = ?, review_notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), payload.notes, candidate_id),
            )
            db.execute(
                """INSERT INTO scheme_approval_history
                (candidate_id, scheme_id, actor_user_id, action, notes, before_data, after_data)
                VALUES (?, ?, ?, 'reject_candidate', ?, ?, ?)""",
                (
                    candidate_id,
                    candidate["scheme_id"],
                    user["id"],
                    payload.notes,
                    json.dumps(before_data, ensure_ascii=False),
                    json.dumps({"status": "rejected"}, ensure_ascii=False),
                ),
            )
            db.execute(
                """UPDATE scheme_change_logs SET decision = 'rejected',
                decided_by = ?, decided_at = ? WHERE candidate_id = ? AND decision = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), candidate_id),
            )
            after_data = {"status": "rejected"}
        elif candidate["candidate_type"] == "new_scheme":
            if not payload.scheme:
                raise HTTPException(
                    status_code=422,
                    detail="Complete the official scheme details in the review form before approval.",
                )
            allowed_urls = {
                candidate["source_url"],
                extracted.get("application_url"),
            }
            if payload.scheme.source_url not in allowed_urls:
                raise HTTPException(
                    status_code=422,
                    detail="The scheme application URL must match the discovered official source or its extracted application link.",
                )
            try:
                _validate_source_url(payload.scheme.source_url)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error
            prepared_scheme = validate_scheme_input(payload.scheme)
            scheme_id = re.sub(
                r"[^a-z0-9]+", "-", payload.scheme.name.lower()
            ).strip("-")[:65]
            if not scheme_id:
                raise HTTPException(status_code=422, detail="Scheme name must contain letters or numbers")
            if db.execute("SELECT id FROM schemes WHERE id = ?", (scheme_id,)).fetchone():
                scheme_id = f"{scheme_id}-{candidate_id[:6]}"
            try:
                insert_scheme_record(db, scheme_id, prepared_scheme, "web_scrape")
            except INTEGRITY_ERRORS as error:
                raise HTTPException(status_code=409, detail="A scheme with this name already exists") from error
            today = date.today().isoformat()
            app_deadline = prepared_scheme.get("application_deadline") or prepared_scheme.get("deadline")
            app_status = (
                "closed"
                if app_deadline and app_deadline < today
                else prepared_scheme.get("application_status", "not_stated")
            )
            db.execute(
                """UPDATE schemes SET status = 'published', lifecycle_status = ?,
                application_status = ?, approved_by = ?, approved_at = ?,
                last_verified_at = ?, approval_notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?""",
                (
                    "application_closed" if app_status == "closed" else "active",
                    app_status,
                    user["id"],
                    datetime.now(timezone.utc).isoformat(),
                    today,
                    payload.notes,
                    scheme_id,
                ),
            )
            scheme_row = db.execute(
                "SELECT * FROM schemes WHERE id = ?",
                (scheme_id,),
            ).fetchone()
            approved_scheme = scheme_dict(scheme_row)
            db.execute(
                """INSERT INTO scheme_versions
                (scheme_id, version_number, scheme_data, source_id, source_url, approved_by)
                VALUES (?, 1, ?, ?, ?, ?)""",
                (
                    scheme_id,
                    json.dumps(approved_scheme, ensure_ascii=False, default=str),
                    candidate["source_id"],
                    candidate["source_url"],
                    user["id"],
                ),
            )
            db.execute(
                """UPDATE scheme_discovery_candidates SET status = 'approved',
                scheme_id = ?, reviewed_by = ?, reviewed_at = ?, review_notes = ?,
                updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'pending'""",
                (
                    scheme_id,
                    user["id"],
                    datetime.now(timezone.utc).isoformat(),
                    payload.notes,
                    candidate_id,
                ),
            )
            after_data = {"status": "published", "scheme": approved_scheme}
            applied_scheme_id = scheme_id
        elif candidate["candidate_type"] == "scheme_update":
            scheme_row = db.execute(
                "SELECT * FROM schemes WHERE id = ? AND status = 'published'",
                (candidate["scheme_id"],),
            ).fetchone()
            if not scheme_row:
                raise HTTPException(status_code=409, detail="The published scheme for this update no longer exists")
            current_scheme = scheme_dict(scheme_row)
            before_data = current_scheme
            updates: dict[str, Any] = {}
            for extraction_field, scheme_field in _EXTRACTION_TO_SCHEME_FIELD.items():
                if scheme_field not in changed_fields:
                    continue
                value = extracted.get(extraction_field)
                if value in (None, "", []):
                    continue
                if extraction_field == "application_url":
                    try:
                        _validate_source_url(value)
                    except ValueError as error:
                        raise HTTPException(status_code=422, detail=str(error)) from error
                if scheme_field in {
                    "states", "districts", "beneficiary_categories",
                    "occupation_restrictions", "documents", "genders",
                }:
                    if scheme_field == "genders":
                        value = [item.lower() for item in value]
                    updates[scheme_field] = json.dumps(value, ensure_ascii=False)
                else:
                    updates[scheme_field] = value
            date_columns = {
                "application_start_date", "application_deadline", "scheme_valid_from",
                "scheme_valid_until", "source_publication_date",
            }
            for field in date_columns.intersection(updates):
                try:
                    date.fromisoformat(updates[field])
                except (TypeError, ValueError) as error:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Extracted {field} is not a valid calendar date.",
                    ) from error
            merged = {**current_scheme, **updates}
            if (
                merged.get("min_age") is not None
                and merged.get("max_age") is not None
                and merged["min_age"] > merged["max_age"]
            ):
                raise HTTPException(status_code=422, detail="Extracted age limits conflict")
            if (
                merged.get("min_income") is not None
                and merged.get("max_income") is not None
                and merged["min_income"] > merged["max_income"]
            ):
                raise HTTPException(status_code=422, detail="Extracted income limits conflict")
            if updates:
                db.execute(
                    f"""UPDATE schemes SET {', '.join(f'{field} = ?' for field in updates)},
                    last_verified_at = ?, approved_by = ?, approved_at = ?,
                    updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                    tuple(updates.values())
                    + (
                        date.today().isoformat(),
                        user["id"],
                        datetime.now(timezone.utc).isoformat(),
                        candidate["scheme_id"],
                    ),
                )
            updated_row = db.execute(
                "SELECT * FROM schemes WHERE id = ?",
                (candidate["scheme_id"],),
            ).fetchone()
            after_data = scheme_dict(updated_row)
            version_number = db.execute(
                "SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version FROM scheme_versions WHERE scheme_id = ?",
                (candidate["scheme_id"],),
            ).fetchone()["next_version"]
            db.execute(
                """INSERT INTO scheme_versions
                (scheme_id, version_number, scheme_data, source_id, source_url, approved_by)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    candidate["scheme_id"],
                    version_number,
                    json.dumps(after_data, ensure_ascii=False, default=str),
                    candidate["source_id"],
                    candidate["source_url"],
                    user["id"],
                ),
            )
            db.execute(
                """UPDATE scheme_change_logs SET decision = 'approved',
                decided_by = ?, decided_at = ? WHERE candidate_id = ? AND decision = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), candidate_id),
            )
            db.execute(
                """UPDATE scheme_discovery_candidates SET status = 'approved',
                reviewed_by = ?, reviewed_at = ?, review_notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), payload.notes, candidate_id),
            )
            applied_scheme_id = candidate["scheme_id"]
        elif candidate["candidate_type"] == "lifecycle_alert":
            scheme_row = db.execute(
                "SELECT * FROM schemes WHERE id = ?",
                (candidate["scheme_id"],),
            ).fetchone()
            if not scheme_row:
                raise HTTPException(status_code=409, detail="The scheme for this lifecycle alert no longer exists")
            event = extracted.get("lifecycle_event")
            lifecycle_updates = {
                "discontinued": ("inactive", "discontinued", scheme_row["application_status"]),
                "reopened": ("published", "active", "open"),
                "application_opened": (scheme_row["status"], "active", "open"),
                "application_closed": (scheme_row["status"], "application_closed", "closed"),
            }
            if event not in lifecycle_updates:
                raise HTTPException(status_code=409, detail="Candidate contains no verifiable lifecycle event")
            status, lifecycle_status, application_status = lifecycle_updates[event]
            db.execute(
                """UPDATE schemes SET status = ?, lifecycle_status = ?,
                application_status = ?, approved_by = ?, approved_at = ?,
                approval_notes = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
                (
                    status,
                    lifecycle_status,
                    application_status,
                    user["id"],
                    datetime.now(timezone.utc).isoformat(),
                    payload.notes,
                    candidate["scheme_id"],
                ),
            )
            after_data = scheme_dict(
                db.execute("SELECT * FROM schemes WHERE id = ?", (candidate["scheme_id"],)).fetchone()
            )
            db.execute(
                """UPDATE scheme_discovery_candidates SET status = 'approved',
                reviewed_by = ?, reviewed_at = ?, review_notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND status = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), payload.notes, candidate_id),
            )
            db.execute(
                """UPDATE scheme_change_logs SET decision = 'approved',
                decided_by = ?, decided_at = ? WHERE candidate_id = ? AND decision = 'pending'""",
                (user["id"], datetime.now(timezone.utc).isoformat(), candidate_id),
            )
            applied_scheme_id = candidate["scheme_id"]
        else:
            raise HTTPException(status_code=409, detail="Unsupported discovery candidate type")

        db.execute(
            """INSERT INTO scheme_approval_history
            (candidate_id, scheme_id, actor_user_id, action, notes, before_data, after_data)
            VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                candidate_id,
                applied_scheme_id or candidate["scheme_id"],
                user["id"],
                f"{payload.action}_candidate",
                payload.notes,
                json.dumps(before_data, ensure_ascii=False, default=str),
                json.dumps(after_data, ensure_ascii=False, default=str),
            ),
        )

    record_audit(
        user["id"],
        f"{payload.action}_candidate",
        "scheme_discovery_candidate",
        candidate_id,
        before_data,
        after_data,
    )
    _scheme_cache.clear()
    return {
        "candidate_id": candidate_id,
        "status": "approved" if payload.action == "approve" else "rejected",
        "scheme_id": applied_scheme_id or candidate["scheme_id"],
        "scheme": after_data if payload.action == "approve" else None,
    }


@app.post("/api/v1/admin/scheme-sources", status_code=201)
def create_scheme_source(
    payload: SchemeSourceInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    from backend.scheme_source_monitor import DuplicateSourceError, add_registered_source

    try:
        source = add_registered_source(payload.model_dump())
    except DuplicateSourceError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="This source URL is already registered") from error
    record_audit(user["id"], "create", "scheme_source", source["id"], {}, source)
    return source


@app.put("/api/v1/admin/scheme-sources/{source_id}")
def replace_scheme_source(
    source_id: str,
    payload: SchemeSourceInput,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    from backend.scheme_source_monitor import (
        DuplicateSourceError,
        get_registered_sources,
        update_registered_source,
    )

    before = next(
        (item for item in get_registered_sources()["items"] if item["id"] == source_id),
        None,
    )
    if not before:
        raise HTTPException(status_code=404, detail="Source not found")
    try:
        source = update_registered_source(source_id, payload.model_dump())
    except DuplicateSourceError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except INTEGRITY_ERRORS as error:
        raise HTTPException(status_code=409, detail="This source URL is already registered") from error
    record_audit(user["id"], "update", "scheme_source", source_id, before, source)
    return source


@app.delete("/api/v1/admin/scheme-sources/{source_id}")
def disable_scheme_source(source_id: str, user: Any = Depends(admin_user)) -> dict[str, str]:
    from backend.scheme_source_monitor import deactivate_registered_source, get_registered_sources

    before = next(
        (item for item in get_registered_sources()["items"] if item["id"] == source_id),
        None,
    )
    if not before or not deactivate_registered_source(source_id):
        raise HTTPException(status_code=404, detail="Active source not found")
    record_audit(
        user["id"],
        "deactivate",
        "scheme_source",
        source_id,
        before,
        {**before, "active": False},
    )
    return {"status": "inactive", "message": "Source monitoring disabled; scan history was retained."}


def _run_scheme_source_check_job(run_id: str, lock_owner: str) -> None:
    from backend.scheme_source_monitor import (
        SourceCheckBusy,
        _release_job_lock,
        scan_registered_sources,
    )

    checked = errors = candidates = 0
    status = "failed"
    error_message = ""
    try:
        for attempt in range(60):
            try:
                registry_scan = scan_registered_sources(force=True)
                break
            except SourceCheckBusy:
                if attempt == 59:
                    raise
                time.sleep(2)
        checked = registry_scan["checked"]
        errors = registry_scan["errors"]
        candidates = registry_scan["candidates"]
        status = "completed"
    except SourceCheckBusy as error:
        error_message = str(error)
    except Exception as error:
        _logger.exception("Manual scheme source check failed")
        error_message = f"Source scan failed ({type(error).__name__}). Check the Render service logs."
    finally:
        completed_at = datetime.now(timezone.utc).isoformat()
        try:
            with connect_db() as db:
                db.execute(
                    """UPDATE scheme_source_check_runs SET status = ?, completed_at = ?,
                    checked = ?, errors = ?, candidates = ?, error = ?
                    WHERE id = ?""",
                    (
                        status, completed_at, checked, errors, candidates, error_message, run_id,
                    ),
                )
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Could not save manual scheme source check result")
        finally:
            _release_job_lock("manual_scheme_source_check", lock_owner)


@app.post("/api/v1/admin/schemes/check-sources")
def run_scheme_source_checks(user: Any = Depends(admin_user)) -> dict[str, str]:
    from backend.scheme_source_monitor import _claim_job_lock

    lock_owner = _claim_job_lock("manual_scheme_source_check")
    if not lock_owner:
        with connect_db() as db:
            existing = db.execute(
                """SELECT id FROM scheme_source_check_runs WHERE status = 'running'
                ORDER BY started_at DESC LIMIT 1"""
            ).fetchone()
        if existing:
            return {"id": existing["id"], "status": "running"}
        raise HTTPException(status_code=409, detail="A scheme source check is already running")

    run_id = secrets.token_urlsafe(18)
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        with connect_db() as db:
            db.execute(
                """INSERT INTO scheme_source_check_runs (id, status, started_at)
                VALUES (?, 'running', ?)""",
                (run_id, started_at),
            )
        record_audit(
            user["id"],
            "check",
            "scheme_sources",
            "all",
            {},
            {"run_id": run_id, "status": "running"},
        )
        threading.Thread(
            target=_run_scheme_source_check_job,
            args=(run_id, lock_owner),
            name="pahunch-manual-scheme-source-check",
            daemon=True,
        ).start()
    except Exception as error:
        from backend.scheme_source_monitor import _release_job_lock

        try:
            with connect_db() as db:
                db.execute(
                    """UPDATE scheme_source_check_runs SET status = 'failed',
                    completed_at = ?, error = ? WHERE id = ?""",
                    (
                        datetime.now(timezone.utc).isoformat(),
                        "Could not start the source scan worker.",
                        run_id,
                    ),
                )
        except (sqlite3.Error, psycopg.Error):
            _logger.exception("Could not save failed scheme source check startup")
        _release_job_lock("manual_scheme_source_check", lock_owner)
        if isinstance(error, RuntimeError):
            raise HTTPException(status_code=503, detail="Could not start the source scan worker") from error
        raise
    return {"id": run_id, "status": "running"}


@app.get("/api/v1/admin/schemes/check-sources/{run_id}")
def get_scheme_source_check_run(
    run_id: str,
    user: Any = Depends(admin_user),
) -> dict[str, Any]:
    with connect_db() as db:
        row = db.execute(
            """SELECT id, status, started_at, completed_at, checked,
            errors, candidates, error FROM scheme_source_check_runs WHERE id = ?""",
            (run_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Scheme source check run not found")
    return dict(row)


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
        "name", "department", "category", "summary", "benefit", "min_income",
        "max_income", "min_age", "max_age", "states", "districts", "categories",
        "genders", "documents", "government_level", "applicability_scope",
        "region_code", "objectives", "eligibility_criteria", "beneficiary_categories",
        "occupation_restrictions", "application_procedure", "application_start_date",
        "application_deadline", "scheme_valid_from", "scheme_valid_until",
        "source_publication_date", "last_updated_at",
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
        verified_at = (
            datetime.now(timezone.utc).date().isoformat()
            if next_status == "published"
            else existing["last_verified_at"]
        )
        application_deadline = existing["application_deadline"] or existing["deadline"]
        lifecycle_status = (
            "application_closed"
            if next_status == "published"
            and application_deadline
            and application_deadline < date.today().isoformat()
            else (
                "active" if next_status == "published"
                else "archived" if next_status == "inactive"
                else "rejected"
            )
        )
        db.execute(
            """UPDATE schemes SET status = ?, approval_notes = ?, approved_by = ?, approved_at = ?,
            last_verified_at = ?, lifecycle_status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?""",
            (
                next_status,
                payload.notes,
                user["id"],
                datetime.now(timezone.utc).isoformat(),
                verified_at,
                lifecycle_status,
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
        if next_status == "published":
            next_version = db.execute(
                "SELECT COALESCE(MAX(version_number), 0) + 1 AS next_version FROM scheme_versions WHERE scheme_id = ?",
                (scheme_id,),
            ).fetchone()["next_version"]
            source_record = db.execute(
                "SELECT id FROM scheme_sources WHERE source_url = ?",
                (result["source_url"],),
            ).fetchone()
            db.execute(
                """INSERT INTO scheme_versions
                (scheme_id, version_number, scheme_data, source_id, source_url, approved_by)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    scheme_id,
                    next_version,
                    json.dumps(result, ensure_ascii=False, default=str),
                    source_record["id"] if source_record else None,
                    result["source_url"],
                    user["id"],
                ),
            )
        db.execute(
            """INSERT INTO scheme_approval_history
            (scheme_id, actor_user_id, action, notes, before_data, after_data)
            VALUES (?, ?, ?, ?, ?, ?)""",
            (
                scheme_id,
                user["id"],
                payload.action,
                payload.notes,
                json.dumps(before, ensure_ascii=False, default=str),
                json.dumps(result, ensure_ascii=False, default=str),
            ),
        )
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
    state = (profile.get("state") or "").strip()
    district = (profile.get("district") or "").strip()
    cache_key = (
        f"{q.lower()}|{category.lower()}|{state.casefold()}|{district.casefold()}|"
        f"{page}|{page_size}|{sort}|{user['role']}"
    )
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
        if state:
            state_names = [state.casefold()]
            if normalized_state_name(state) == "punjab":
                state_names.append("pb")
            escaped_states = []
            for state_name in state_names:
                escaped_state = state_name.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                escaped_states.append(f'%"{escaped_state}"%')
            state_conditions = " OR ".join("LOWER(states) LIKE ? ESCAPE '!'" for _ in escaped_states)
            conditions.append(f"(COALESCE(states, '[]') IN ('[]', '') OR {state_conditions})")
            params.extend(escaped_states)
        else:
            conditions.append("COALESCE(states, '[]') IN ('[]', '')")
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
        if not scheme_available_in_state(scheme, state, district):
            continue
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
        if not scheme_available_in_state(scheme, profile.get("state"), profile.get("district")):
            raise HTTPException(status_code=404, detail="Scheme not found")
        return assessed_scheme(scheme, profile)


@app.get("/api/v1/eligibility")
def eligibility(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        profile = require_complete_profile(user["id"], db)
        schemes = [
            scheme_dict(row)
            for row in db.execute("SELECT * FROM schemes WHERE status = 'published' ORDER BY featured DESC, name").fetchall()
        ]
        schemes = [
            scheme for scheme in schemes
            if scheme_available_in_state(
                scheme, profile.get("state"), profile.get("district")
            )
        ]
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
        schemes = [
            scheme for scheme in schemes
            if scheme_available_in_state(
                scheme, profile.get("state"), profile.get("district")
            )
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


@app.api_route(
    "/{frontend_path:path}",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    include_in_schema=False,
)
def serve_frontend(frontend_path: str, request: Request) -> FileResponse:
    if frontend_path == "api" or frontend_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")
    if request.method not in {"GET", "HEAD"}:
        raise HTTPException(status_code=404, detail="Not found")

    index_file = FRONTEND_DIST / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="Frontend build is not available")

    requested_file = (FRONTEND_DIST / frontend_path).resolve() if frontend_path else index_file
    if FRONTEND_DIST not in requested_file.parents and requested_file != FRONTEND_DIST:
        raise HTTPException(status_code=404, detail="Not found")
    if requested_file.is_file():
        return FileResponse(requested_file)
    return FileResponse(index_file)
