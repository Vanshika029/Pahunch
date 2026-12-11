from __future__ import annotations

import csv
import hashlib
import io
import re
import zipfile
from pathlib import Path
from urllib.parse import urlsplit


SCHEME_DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "indian_government_schemes_2026_09.zip"
SCHEME_DATASET_DATE = "2026-09-20"
_URL_PATTERN = re.compile(r"https://[^\s,;<>\"']+", re.IGNORECASE)
_ID_PATTERN = re.compile(r"[^a-z0-9-]+")


def _official_reference(source_text: str) -> str:
    references: list[tuple[int, int, str]] = []
    for line_number, line in enumerate(source_text.splitlines()):
        label = line.split("https://", 1)[0].casefold()
        if "official website" in label or "official web portal" in label:
            priority = 0
        elif "official portal" in label or "application portal" in label or "scheme/application portal" in label:
            priority = 1
        elif "portal" in label or "application" in label or "apply" in label:
            priority = 2
        elif "website" in label or "scheme details" in label or "details" in label:
            priority = 3
        else:
            priority = 4
        for match in _URL_PATTERN.finditer(line):
            candidate = match.group(0).rstrip(").,;]")
            try:
                parsed = urlsplit(candidate)
            except ValueError:
                continue
            if parsed.scheme.casefold() == "https" and parsed.hostname and not parsed.username and not parsed.password:
                references.append((priority, line_number, candidate))
    if not references:
        return ""
    return min(references)[2]


def _documents(value: str) -> list[str]:
    lines = [line.strip(" \t-*") for line in value.splitlines() if line.strip()]
    documents = [re.sub(r"^\d+[\.\)]\s*", "", line).strip() for line in lines]
    documents = [document[:300] for document in documents if document]
    if not documents:
        return ["Confirm required documents on the official source"]
    return documents[:20]


def _category(value: str) -> str:
    normalized = value.casefold()
    if "agriculture" in normalized or "farmer" in normalized or "rural" in normalized:
        return "Agriculture"
    if "education" in normalized or "learning" in normalized or "scholarship" in normalized:
        return "Education"
    if "health" in normalized or "wellness" in normalized:
        return "Healthcare"
    if "housing" in normalized or "shelter" in normalized:
        return "Housing"
    if "business" in normalized or "entrepreneur" in normalized:
        return "Business"
    if "energy" in normalized:
        return "Energy"
    if "employment" in normalized or "skill" in normalized or "livelihood" in normalized:
        return "Livelihoods"
    if "insurance" in normalized or "financial" in normalized or "banking" in normalized:
        return "Insurance"
    return "Social welfare"


def load_scheme_dataset_records(
    regions: dict[str, tuple[str, str]],
    archive_path: Path = SCHEME_DATASET_PATH,
) -> list[dict[str, object]]:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            csv_files = [name for name in archive.namelist() if name.casefold().endswith(".csv")]
            if len(csv_files) != 1:
                raise RuntimeError("The bundled scheme dataset must contain exactly one CSV file.")
            with archive.open(csv_files[0]) as source:
                reader = csv.DictReader(io.TextIOWrapper(source, encoding="utf-8-sig", newline=""))
                required = {
                    "slug", "scheme_name", "state", "department", "categories",
                    "brief_description", "benefits", "eligibility_criteria",
                    "application_process", "documents", "source_url",
                }
                if not reader.fieldnames or not required.issubset(reader.fieldnames):
                    raise RuntimeError("The bundled scheme dataset is missing required columns.")

                records: list[dict[str, object]] = []
                for row in reader:
                    name = (row.get("scheme_name") or "").strip()
                    slug = _ID_PATTERN.sub("-", (row.get("slug") or "").strip().casefold()).strip("-")
                    source_url = _official_reference(row.get("source_url") or "")
                    if not name or not slug or not source_url or len(source_url) > 500:
                        continue

                    state = (row.get("state") or "").strip()
                    region = regions.get(state.casefold())
                    states = [] if state.casefold() in {"pan india", "india", "national"} else [state]
                    government_level = "central" if not states else (region[1] if region else "state")
                    region_code = "IN" if not states else (region[0] if region else "")
                    eligibility = (row.get("eligibility_criteria") or "").strip()
                    records.append({
                        "id": f"kaggle-2026-{slug}",
                        "name": name[:160],
                        "department": (row.get("department") or "Not specified").strip()[:160],
                        "category": _category(row.get("categories") or ""),
                        "summary": (row.get("brief_description") or name).strip()[:1000],
                        "benefit": (row.get("benefits") or "Confirm benefits on the official source").strip()[:300],
                        "states": states,
                        "government_level": government_level,
                        "applicability_scope": "national" if not states else "state",
                        "region_code": region_code,
                        "documents": _documents(row.get("documents") or ""),
                        "source_url": source_url,
                        "application_procedure": (row.get("application_process") or "").strip()[:3000],
                        "eligibility_criteria": eligibility[:3000],
                        "eligibility_notes": (
                            "Unverified third-party dataset snapshot (2026-09-20). Verify eligibility, "
                            "benefit, documents, and that this HTTPS reference is the correct application "
                            f"site before publishing. Dataset eligibility text: {eligibility}"
                        )[:1000],
                        "application_status": "not_stated",
                        "window_notes": "Application availability was not verified; check the official source.",
                    })
                return records
    except (OSError, zipfile.BadZipFile, csv.Error) as error:
        raise RuntimeError(f"Could not read the bundled scheme dataset at {archive_path}.") from error


def select_initial_publication_ids(
    records: list[dict[str, object]],
    limit: int | None = 500,
) -> list[str]:
    placeholder_documents = ["Confirm required documents on the official source"]
    eligible = []
    for record in records:
        host = (urlsplit(str(record["source_url"])).hostname or "").casefold()
        official_domain = host.endswith(".gov.in") or host.endswith(".nic.in")
        complete_details = (
            len(str(record["summary"])) >= 50
            and len(str(record["benefit"])) >= 20
            and len(str(record["eligibility_criteria"])) >= 30
            and len(str(record["application_procedure"])) >= 30
            and record["documents"] != placeholder_documents
        )
        if official_domain and complete_details:
            eligible.append(record)

    if limit is not None and len(eligible) < limit:
        raise RuntimeError(
            f"The bundled dataset has only {len(eligible)} schemes meeting the initial publication checks; "
            f"{limit} are required."
        )

    eligible.sort(
        key=lambda record: hashlib.sha256(str(record["id"]).encode("utf-8")).digest()
    )
    selected = eligible if limit is None else eligible[:limit]
    return [str(record["id"]) for record in selected]
