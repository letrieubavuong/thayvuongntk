"""
Storage layer for exams & student submissions.
- Uses Supabase PostgREST API when SUPABASE_URL and SUPABASE_KEY are set (for Vercel production).
- Falls back to a local JSON file (data/db.json) for instant local testing.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

_raw_url = os.environ.get("SUPABASE_URL", "").strip().strip('"').strip("'").rstrip("/")
if _raw_url and not _raw_url.startswith(("http://", "https://")):
    _raw_url = "https://" + _raw_url
SUPABASE_URL = _raw_url
SUPABASE_KEY = (os.environ.get("SUPABASE_KEY", "") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")).strip().strip('"').strip("'")

LOCAL_DB_PATH = (
    Path("/tmp/ex_test_db.json")
    if os.environ.get("VERCEL")
    else Path(__file__).resolve().parent.parent / "data" / "db.json"
)


def is_supabase_enabled() -> bool:
    return bool(SUPABASE_URL and SUPABASE_KEY)


def _supa_headers() -> Dict[str, str]:
    headers = {
        "apikey": SUPABASE_KEY,
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }
    # Legacy JWT keys (eyJ...) require Bearer token; new sb_secret_/sb_publishable_ keys only use apikey
    if SUPABASE_KEY.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {SUPABASE_KEY}"
    return headers


def _load_local_db() -> Dict[str, Any]:
    if not LOCAL_DB_PATH.exists():
        return {"exams": {}, "submissions": [], "sessions": {}}
    with open(LOCAL_DB_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    data.setdefault("sessions", {})
    return data


def _save_local_db(db: Dict[str, Any]) -> None:
    LOCAL_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCAL_DB_PATH, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)


async def save_exam(exam: Dict[str, Any]) -> Dict[str, Any]:
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            headers = _supa_headers()
            headers["Prefer"] = "resolution=merge-duplicates,return=representation"
            r = await client.post(
                f"{SUPABASE_URL}/rest/v1/exams",
                headers=headers,
                json=exam,
            )
            if r.status_code == 400 and any(k in exam for k in ("is_closed", "lock_until_all_done", "announcement", "shuffle_per_student", "allowed_students", "mode", "assigned_at", "due_at")):
                trimmed = {k: v for k, v in exam.items() if k not in ("is_closed", "lock_until_all_done", "announcement", "shuffle_per_student", "allowed_students", "mode", "assigned_at", "due_at")}
                r = await client.post(
                    f"{SUPABASE_URL}/rest/v1/exams",
                    headers=headers,
                    json=trimmed,
                )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else exam

    db = _load_local_db()
    exam_copy = dict(exam)
    exam_copy.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    db["exams"][exam["code"]] = exam_copy
    _save_local_db(db)
    return exam_copy


async def get_exam(code: str) -> Optional[Dict[str, Any]]:
    code = code.strip().upper()
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{SUPABASE_URL}/rest/v1/exams",
                headers=_supa_headers(),
                params={"code": f"eq.{code}", "select": "*"},
            )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else None

    db = _load_local_db()
    return db["exams"].get(code)


async def list_exams() -> List[Dict[str, Any]]:
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{SUPABASE_URL}/rest/v1/exams",
                headers=_supa_headers(),
                params={"select": "code,title,duration_minutes,show_explanation,created_at,questions", "order": "created_at.desc"},
            )
            r.raise_for_status()
            return r.json()

    db = _load_local_db()
    exams = list(db["exams"].values())
    exams.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return exams


async def delete_exam(code: str) -> bool:
    code = code.strip().upper()
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.delete(
                f"{SUPABASE_URL}/rest/v1/exams",
                headers=_supa_headers(),
                params={"code": f"eq.{code}"},
            )
            r.raise_for_status()
            return True

    db = _load_local_db()
    if code in db["exams"]:
        del db["exams"][code]
        db["submissions"] = [s for s in db["submissions"] if s.get("exam_code") != code]
        db["sessions"] = {
            k: v for k, v in db.get("sessions", {}).items() if not k.startswith(f"{code}::")
        }
        _save_local_db(db)
        return True
    return False


async def get_session(exam_code: str, student_id: str) -> Optional[Dict[str, Any]]:
    exam_code = exam_code.strip().upper()
    student_id = student_id.strip().upper()
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{SUPABASE_URL}/rest/v1/exam_sessions",
                headers=_supa_headers(),
                params={
                    "exam_code": f"eq.{exam_code}",
                    "student_id": f"eq.{student_id}",
                    "select": "*",
                },
            )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else None

    db = _load_local_db()
    return db.get("sessions", {}).get(f"{exam_code}::{student_id}")


async def upsert_session(session: Dict[str, Any]) -> Dict[str, Any]:
    exam_code = session["exam_code"].strip().upper()
    student_id = session["student_id"].strip().upper()
    session["exam_code"] = exam_code
    session["student_id"] = student_id
    now_iso = datetime.now(timezone.utc).isoformat()
    session["last_seen_at"] = now_iso

    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            headers = _supa_headers()
            headers["Prefer"] = "resolution=merge-duplicates,return=representation"
            r = await client.post(
                f"{SUPABASE_URL}/rest/v1/exam_sessions",
                headers=headers,
                json=session,
            )
            # Fallback: only strip the specific optional column(s) missing in Supabase
            for _ in range(4):
                if r.status_code != 400:
                    break
                err_txt = r.text
                removed = False
                for col in ("violation_count", "idle_seconds", "last_warning", "draft_answers"):
                    if col in session and col in err_txt:
                        session = {k: v for k, v in session.items() if k != col}
                        removed = True
                        break
                if not removed:
                    break
                r = await client.post(
                    f"{SUPABASE_URL}/rest/v1/exam_sessions",
                    headers=headers,
                    json=session,
                )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else session

    db = _load_local_db()
    key = f"{exam_code}::{student_id}"
    existing = db.get("sessions", {}).get(key, {})
    merged = {**existing, **session}
    merged.setdefault("started_at", now_iso)
    db["sessions"][key] = merged
    _save_local_db(db)
    return merged


async def list_sessions(exam_code: str) -> List[Dict[str, Any]]:
    exam_code = exam_code.strip().upper()
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{SUPABASE_URL}/rest/v1/exam_sessions",
                headers=_supa_headers(),
                params={"exam_code": f"eq.{exam_code}", "order": "last_seen_at.desc"},
            )
            r.raise_for_status()
            return r.json()

    db = _load_local_db()
    prefix = f"{exam_code}::"
    sessions = [v for k, v in db.get("sessions", {}).items() if k.startswith(prefix)]
    sessions.sort(key=lambda x: x.get("last_seen_at", ""), reverse=True)
    return sessions


async def save_submission(sub: Dict[str, Any]) -> Dict[str, Any]:
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.post(
                f"{SUPABASE_URL}/rest/v1/submissions",
                headers=_supa_headers(),
                json=sub,
            )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else sub

    db = _load_local_db()
    sub_copy = dict(sub)
    sub_copy["id"] = len(db["submissions"]) + 1
    sub_copy["submitted_at"] = datetime.now(timezone.utc).isoformat()
    db["submissions"].append(sub_copy)
    _save_local_db(db)
    return sub_copy


async def list_submissions(exam_code: str) -> List[Dict[str, Any]]:
    exam_code = exam_code.strip().upper()
    if is_supabase_enabled():
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(
                f"{SUPABASE_URL}/rest/v1/submissions",
                headers=_supa_headers(),
                params={"exam_code": f"eq.{exam_code}", "order": "submitted_at.desc"},
            )
            r.raise_for_status()
            return r.json()

    db = _load_local_db()
    subs = [s for s in db["submissions"] if s.get("exam_code") == exam_code]
    subs.sort(key=lambda x: x.get("submitted_at", ""), reverse=True)
    return subs
