from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import time
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict, EmailStr, Field


BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env")
DB_PATH = Path(os.getenv("PAHUNCH_DB", BASE_DIR / "data" / "pahunch.db"))
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
JWT_SECRET = os.getenv("PAHUNCH_JWT_SECRET", "development-only-change-me")
SMTP_EMAIL = os.getenv("PAHUNCH_SMTP_EMAIL", "").strip()
SMTP_APP_PASSWORD = os.getenv("PAHUNCH_SMTP_APP_PASSWORD", "").replace(" ", "")
PUBLIC_APP_URL = os.getenv("PAHUNCH_PUBLIC_URL", "http://localhost:5173").rstrip("/")
TRANSLATION_CATALOG = json.loads((BASE_DIR / "translations.json").read_text(encoding="utf-8"))
TOKEN_TTL_HOURS = 12
SCHEME_CACHE_TTL = 30
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
_scheme_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_request_counts: dict[str, tuple[int, float]] = {}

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
                email_verified INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS email_verification_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id {'BIGINT' if DATABASE_URL else 'INTEGER'} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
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
            CREATE INDEX IF NOT EXISTS idx_schemes_category ON schemes(category);
            CREATE INDEX IF NOT EXISTS idx_help_requests_status ON help_requests(status, claimed_by);
        """
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)
        if DATABASE_URL:
            db.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified INTEGER NOT NULL DEFAULT 1")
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
            user_columns = {column["name"] for column in db.execute("PRAGMA table_info(users)").fetchall()}
            if "email_verified" not in user_columns:
                db.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 1")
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
        db.execute("UPDATE schemes SET status = 'published' WHERE status IN ('', 'draft') AND is_sample_data = 1")
        if db.execute("SELECT COUNT(*) AS count FROM schemes").fetchone()["count"] == 0:
            today = datetime.now(timezone.utc).date().isoformat()
            db.executemany(
                """INSERT INTO schemes
                (id, name, department, category, summary, benefit, max_income, min_age, max_age,
                 states, categories, genders, documents, deadline, featured, source_url, last_verified_at, is_sample_data, status)
                 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    ("pm-kisan", "PM-KISAN Samman Nidhi", "Ministry of Agriculture", "Agriculture",
                     "Income support for eligible landholding farmer families.", "₹6,000 per year", None, 18, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Land ownership records", "Bank passbook"]),
                     None, 1, "https://pmkisan.gov.in/", today, 1, "published"),
                    ("ayushman-bharat", "Ayushman Bharat PM-JAY", "Ministry of Health", "Healthcare",
                     "Cashless hospital cover for eligible families at empanelled hospitals.", "Health cover up to ₹5 lakh per family", 300000, 0, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Ration card", "Income certificate"]),
                     None, 1, "https://pmjay.gov.in/", today, 1, "published"),
                    ("pm-awas-urban", "PM Awas Yojana – Urban 2.0", "Ministry of Housing", "Housing",
                     "Support to eligible urban families seeking a pucca home.", "Housing assistance up to ₹2.5 lakh", 900000, 18, None,
                     "[]", "[]", "[]", json.dumps(["Aadhaar card", "Income certificate", "Proof of no pucca house"]),
                     None, 1, "https://pmay-urban.gov.in/", today, 1, "published"),
                    ("sukanya-samriddhi", "Sukanya Samriddhi Yojana", "Ministry of Finance", "Education",
                     "Long-term savings account for the future of a girl child under 10.", "Tax-saving savings account with competitive interest", None, 0, 10,
                     "[]", "[]", json.dumps(["female"]), json.dumps(["Girl child's birth certificate", "Parent/guardian Aadhaar", "Address proof"]),
                     None, 0, "https://www.indiapost.gov.in/", today, 1, "published"),
                    ("national-scholarship", "National Scholarship Portal", "Ministry of Education", "Education",
                     "A single-window portal for central and state student scholarships.", "Scholarship support varies by programme", 250000, 16, 30,
                     "[]", "[]", "[]", json.dumps(["Previous-year marksheet", "Income certificate", "Bank account details", "Aadhaar card"]),
                     None, 0, "https://scholarships.gov.in/", today, 1, "published"),
                    ("pm-mudra", "Pradhan Mantri MUDRA Yojana", "Ministry of Finance", "Business",
                     "Loans for small businesses and micro-enterprises through lending institutions.", "Collateral-free business loans up to ₹20 lakh", None, 18, None,
                     "[]", "[]", "[]", json.dumps(["Business plan", "Identity proof", "Address proof", "Bank statements"]),
                     None, 0, "https://www.mudra.org.in/", today, 1, "published"),
                ],
            )
        seed_national_schemes(db)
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
        if not DATABASE_URL:
            db.execute("UPDATE users SET email_verified = 1 WHERE email = ?", ("demo@pahunch.in",))


@app.on_event("startup")
def on_startup() -> None:
    initialize_database()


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
    if scheme.get("eligibility_notes"):
        reasons.append(scheme["eligibility_notes"])
    return reasons


class RegisterInput(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    full_name: str = Field(min_length=2, max_length=100)


class LoginInput(BaseModel):
    email: EmailStr
    password: str


class VerifyEmailInput(BaseModel):
    token: str = Field(min_length=32, max_length=200)


class ProfileInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    age: int = Field(ge=0, le=120)
    annual_income: int = Field(ge=0, le=100_000_000)
    state: str = Field(min_length=2, max_length=80)
    category: str = Field(default="", max_length=40)
    gender: str = Field(default="", max_length=30)


class AssistantInput(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    language: str = Field(default="en", pattern="^(en|hi|pa|him)$")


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


def validate_scheme_input(payload: SchemeInput) -> dict[str, Any]:
    if payload.min_age is not None and payload.max_age is not None and payload.min_age > payload.max_age:
        raise HTTPException(status_code=422, detail="Minimum age cannot exceed maximum age")
    if not payload.source_url.startswith("https://"):
        raise HTTPException(status_code=422, detail="Scheme source URL must use HTTPS")
    last_verified_at = payload.last_verified_at or datetime.now(timezone.utc).date().isoformat()
    return {
        **payload.model_dump(exclude={"states", "categories", "genders", "documents", "last_verified_at", "is_sample_data"}),
        "states": json.dumps(payload.states),
        "categories": json.dumps(payload.categories),
        "genders": json.dumps([gender.lower() for gender in payload.genders]),
        "documents": json.dumps(payload.documents),
        "featured": int(payload.featured),
        "last_verified_at": last_verified_at,
        "application_status": payload.application_status,
        "window_notes": payload.window_notes,
        "is_sample_data": int(payload.is_sample_data),
    }


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": "Pahunch API",
        "version": "1.0.0",
        "storage": "Neon PostgreSQL" if DATABASE_URL else "Local SQLite",
    }


@app.get("/api/v1/translations/{language}")
def get_translations(language: str) -> dict[str, Any]:
    if language == "en":
        return {"language": language, "ui": {}, "categories": {}, "schemes": {}}
    catalogs = TRANSLATION_CATALOG["languages"]
    if language not in catalogs:
        raise HTTPException(status_code=404, detail="Unsupported language")
    requested = catalogs[language]
    hindi = catalogs["hi"]
    return {
        "language": language,
        "ui": {**hindi["ui"], **requested["ui"]},
        "categories": {**hindi["categories"], **requested["categories"]},
        "schemes": requested["schemes"],
        "assistant": requested.get("assistant", {}),
    }


@app.post("/api/v1/auth/register", status_code=201)
def register(payload: RegisterInput) -> dict[str, Any]:
    if not SMTP_EMAIL or not SMTP_APP_PASSWORD:
        raise HTTPException(
            status_code=503,
            detail="Email verification is not configured. Set PAHUNCH_SMTP_EMAIL and PAHUNCH_SMTP_APP_PASSWORD in .env.",
        )
    raw_token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    expires_at = (datetime.now(timezone.utc) + timedelta(hours=24)).replace(tzinfo=None).isoformat()
    with connect_db() as db:
        try:
            cursor = db.execute(
                "INSERT INTO users(email, password_hash, full_name) VALUES (?, ?, ?) RETURNING id",
                (payload.email.lower(), password_hash(payload.password), payload.full_name),
            )
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="An account with this email already exists") from error
        user = db.execute("SELECT * FROM users WHERE id = ?", (cursor.fetchone()["id"],)).fetchone()
        db.execute("INSERT INTO profiles(user_id) VALUES (?)", (user["id"],))
        db.execute(
            "INSERT INTO email_verification_tokens(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (token_hash, user["id"], expires_at),
        )
        user_id = user["id"]
    try:
        send_verification_email(payload.email.lower(), payload.full_name, raw_token)
    except (OSError, smtplib.SMTPException) as error:
        with connect_db() as db:
            db.execute("DELETE FROM users WHERE id = ?", (user_id,))
        raise HTTPException(status_code=503, detail="Unable to send the verification email. Check Gmail SMTP settings and try again.") from error
    return {"message": "Account created. Check your email and verify your address before signing in."}


def send_verification_email(email: str, full_name: str, token: str) -> None:
    message = EmailMessage()
    message["Subject"] = "Verify your Pahunch email"
    message["From"] = SMTP_EMAIL
    message["To"] = email
    verification_url = f"{PUBLIC_APP_URL}/?verify_email={token}"
    message.set_content(
        f"Hello {full_name},\n\n"
        "Verify your email address to activate your Pahunch account:\n"
        f"{verification_url}\n\n"
        "This link expires in 24 hours. If you did not create this account, ignore this message."
    )
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
        server.login(SMTP_EMAIL, SMTP_APP_PASSWORD)
        server.send_message(message)


@app.post("/api/v1/auth/verify-email")
def verify_email(payload: VerifyEmailInput) -> dict[str, str]:
    token_hash = hashlib.sha256(payload.token.encode()).hexdigest()
    with connect_db() as db:
        token = db.execute(
            """SELECT user_id FROM email_verification_tokens
            WHERE token_hash = ? AND expires_at > CURRENT_TIMESTAMP""",
            (token_hash,),
        ).fetchone()
        if not token:
            raise HTTPException(status_code=400, detail="Verification link is invalid or expired. Create a new account and try again.")
        db.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (token["user_id"],))
        db.execute("DELETE FROM email_verification_tokens WHERE user_id = ?", (token["user_id"],))
    return {"message": "Email verified. You can now sign in."}


@app.post("/api/v1/auth/login")
def login(payload: LoginInput) -> dict[str, Any]:
    with connect_db() as db:
        user = db.execute("SELECT * FROM users WHERE email = ?", (payload.email.lower(),)).fetchone()
        if not user or not password_matches(payload.password, user["password_hash"]):
            raise HTTPException(status_code=401, detail="Email or password is incorrect")
        if not user["email_verified"]:
            raise HTTPException(status_code=403, detail="Verify your email address from the link sent to your inbox before signing in.")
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
    return {"items": [dict(record) for record in records], "total": len(records)}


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
            WHERE va.status = 'approved' AND u.email_verified = 1 AND u.id <> ?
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


@app.get("/api/v1/volunteer/help-requests")
def list_volunteer_help_requests(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        require_approved_volunteer(user, db)
        available_volunteers = db.execute(
            """SELECT COUNT(*) AS total FROM volunteer_applications va
            JOIN users u ON u.id = va.user_id
            WHERE va.status = 'approved' AND u.email_verified = 1"""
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
    scheme["id"] = scheme_id
    scheme["status"] = "draft"
    scheme["approval_notes"] = ""
    scheme["approved_by"] = None
    scheme["approved_at"] = None
    scheme["catalog_source"] = "manual"
    columns = [
        "id", "name", "department", "category", "summary", "benefit", "max_income",
        "min_age", "max_age", "states", "categories", "genders", "documents",
        "deadline", "featured", "source_url", "last_verified_at", "application_status",
        "window_notes", "eligibility_notes", "is_sample_data",
        "status", "approval_notes", "approved_by", "approved_at", "catalog_source",
    ]
    values = [scheme[column] for column in columns]
    placeholders = ", ".join("?" for _ in columns)
    with connect_db() as db:
        try:
            db.execute(
                f"INSERT INTO schemes ({', '.join(columns)}) VALUES ({placeholders})",
                tuple(values),
            )
        except INTEGRITY_ERRORS as error:
            raise HTTPException(status_code=409, detail="A scheme with this name already exists") from error
        row = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        result = scheme_dict(row)
    record_audit(user["id"], "create", "scheme", scheme_id, {}, result)
    _scheme_cache.clear()
    return result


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
        "deadline", "featured", "source_url", "last_verified_at", "application_status",
        "window_notes", "eligibility_notes", "is_sample_data",
    ]
    with connect_db() as db:
        existing = db.execute("SELECT * FROM schemes WHERE id = ?", (scheme_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Scheme not found")
        before = scheme_dict(existing)
        try:
            db.execute(
                f"UPDATE schemes SET {', '.join(f'{column} = ?' for column in columns)} WHERE id = ?",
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
        db.execute(
            "UPDATE schemes SET status = ?, approval_notes = ?, approved_by = ?, approved_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (next_status, payload.notes, user["id"], datetime.now(timezone.utc).isoformat(), scheme_id),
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
        reasons = eligibility_reasons(scheme, profile)
        enriched.append({**scheme, "eligible": not reasons, "eligibility_reasons": reasons})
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
        reasons = eligibility_reasons(scheme, profile)
        return {**scheme, "eligible": not reasons, "eligibility_reasons": reasons}


@app.get("/api/v1/eligibility")
def eligibility(user: Any = Depends(current_user)) -> dict[str, Any]:
    with connect_db() as db:
        profile = require_complete_profile(user["id"], db)
        schemes = [scheme_dict(row) for row in db.execute("SELECT * FROM schemes WHERE status = 'published' ORDER BY featured DESC, name").fetchall()]
        matches = []
        for scheme in schemes:
            reasons = eligibility_reasons(scheme, profile)
            matches.append({**scheme, "eligible": not reasons, "eligibility_reasons": reasons})
    return {"profile_complete": all(profile.get(field) not in (None, "") for field in ("age", "annual_income", "state")), "eligible_count": sum(item["eligible"] for item in matches), "schemes": matches}


@app.post("/api/v1/assistant/chat")
def assistant_chat(payload: AssistantInput, user: Any = Depends(current_user)) -> dict[str, Any]:
    message = payload.message.lower()
    language = payload.language
    assistant_texts = (
        {
            "eligible_intro": "Based on the details in your profile, you may be eligible for {names}. Check each scheme's official criteria before applying.",
            "no_schemes": "no schemes yet",
            "scheme_details": "{name} is offered by the {department}. {summary} The listed benefit is {benefit}. Required documents: {documents}. Official website: {source_url}. Verify the current rules there.",
            "documents": "Documents vary by scheme. Open a scheme card to see its checklist. Common items include Aadhaar, proof of residence, an income certificate, and bank account details.",
            "application_status": "Pahunch does not track applications submitted on government websites. Visit the scheme's official website to apply and check its status.",
            "default": "I can help you find eligible schemes and understand their benefits and document checklists. Open a scheme's official website to apply.",
        }
        if language == "en"
        else TRANSLATION_CATALOG["languages"][language]["assistant"]
    )

    def localized_reply(key: str, **values: str) -> str:
        return assistant_texts[key].format(**values)

    with connect_db() as db:
        profile = require_complete_profile(user["id"], db)
        schemes = [scheme_dict(row) for row in db.execute("SELECT * FROM schemes WHERE status = 'published' ORDER BY featured DESC, name").fetchall()]
    matches = [
        scheme for scheme in schemes
        if any(word in f"{scheme['name']} {scheme['category']} {scheme['summary']}".lower() for word in message.split() if len(word) > 3)
    ]
    if any(term in message for term in (
        "eligible", "match", "for me", "recommend", "पात्र", "मेरे लिए", "योग्य",
        "ਯੋਗ", "ਪਾਤਰ", "ਮੇਰੇ ਲਈ", "ਸੁਝਾਅ",
    )):
        eligible = [scheme for scheme in schemes if not eligibility_reasons(scheme, profile)]
        names = ", ".join(scheme["name"] for scheme in eligible[:4]) or assistant_texts["no_schemes"]
        reply = localized_reply("eligible_intro", names=names)
        references = [scheme["id"] for scheme in eligible[:4]]
    elif matches:
        scheme = matches[0]
        reply = localized_reply(
            "scheme_details",
            name=scheme["name"],
            department=scheme["department"],
            summary=scheme["summary"],
            benefit=scheme["benefit"],
            documents=", ".join(scheme["documents"]),
            source_url=scheme["source_url"],
        )
        references = [scheme["id"]]
    elif any(term in message for term in (
        "document", "documents", "paper", "bring", "दस्तावेज़", "दस्तावेज", "कागज़",
        "ਦਸਤਾਵੇਜ਼", "ਕਾਗਜ਼",
    )):
        reply = localized_reply("documents")
        references = []
    elif any(term in message for term in (
        "track", "status", "application", "आवेदन", "स्थिति", "ਅਰਜ਼ੀ", "ਦਰਖ਼ਾਸਤ", "ਸਥਿਤੀ",
    )):
        reply = localized_reply("application_status")
        references = []
    else:
        reply = localized_reply("default")
        references = []
    return {"reply": reply, "scheme_ids": references, "assistant_mode": "rules-based demo"}
