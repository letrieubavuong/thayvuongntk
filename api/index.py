"""
FastAPI backend for the Vercel + Supabase ex_test Online Exam App.
Works both as a Vercel Python Serverless Function (/api/index.py)
and locally via run_local.py.
"""

from __future__ import annotations

import os
import random
import string
import sys
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from urllib.parse import parse_qs, unquote, urlencode

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
import httpx

# Ensure api/ directory is on sys.path for Vercel serverless imports
API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from ex_test_parser import parse_ex_test_with_stats
from storage import (
    SUPABASE_KEY,
    SUPABASE_URL,
    _supa_headers,
    delete_exam,
    get_exam,
    get_session,
    is_supabase_enabled,
    list_exams,
    list_sessions,
    list_submissions,
    save_exam,
    save_submission,
    upsert_session,
)

ADMIN_PASSWORD = (os.environ.get("ADMIN_PASSWORD") or "123456").strip()

app = FastAPI(title="ex_test Online Exam API")


def _check_admin(password: Optional[str]) -> None:
    if (password or "") != ADMIN_PASSWORD:
        raise HTTPException(status_code=401, detail="Sai mật khẩu giáo viên.")


def _gen_code(length: int = 6) -> str:
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(random.choice(chars) for _ in range(length))


def _normalize_short_ans(val: str) -> str:
    return (val or "").strip().replace(" ", "").replace(",", ".").lower()


class ParseReq(BaseModel):
    tex: str


class CreateExamReq(BaseModel):
    code: Optional[str] = None
    title: str
    duration_minutes: int = 45
    show_explanation: bool = True
    lock_until_all_done: bool = True
    shuffle_per_student: bool = False
    allowed_students: List[Dict[str, str]] = []
    questions: List[Dict[str, Any]]


class JoinReq(BaseModel):
    student_id: Optional[str] = None
    student_name: str
    student_class: str = ""


class HeartbeatReq(BaseModel):
    student_id: str
    answered_count: int = 0
    violation_count: int = 0
    idle_seconds: int = 0
    last_warning: str = ""
    draft_answers: Optional[Dict[str, Any]] = None


class SubmitReq(BaseModel):
    student_id: Optional[str] = None
    student_name: str
    student_class: str = ""
    answers: Dict[str, Any]  # keyed by question index (str(i))
    violation_count: int = 0


@app.get("/api/health")
async def health():
    info: Dict[str, Any] = {
        "ok": True,
        "storage": "supabase" if is_supabase_enabled() else "local_json",
    }
    if is_supabase_enabled():
        from urllib.parse import urlparse
        parsed_u = urlparse(SUPABASE_URL)
        info["url_check"] = {
            "scheme": parsed_u.scheme,
            "has_dot": "." in (parsed_u.netloc or ""),
            "ends_supabase": (parsed_u.netloc or "").endswith(".supabase.co"),
        }
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r1 = await client.get(
                    f"{SUPABASE_URL}/rest/v1/exams",
                    headers=_supa_headers(),
                    params={"select": "code", "limit": "1"},
                )
                r2 = await client.get(
                    f"{SUPABASE_URL}/rest/v1/exam_sessions",
                    headers=_supa_headers(),
                    params={"select": "student_id,violation_count,idle_seconds,last_warning,draft_answers", "limit": "1"},
                )
                r3 = await client.get(
                    f"{SUPABASE_URL}/rest/v1/submissions",
                    headers=_supa_headers(),
                    params={"select": "id,student_id", "limit": "1"},
                )
                info["tables"] = {
                    "exams": r1.status_code,
                    "exam_sessions": r2.status_code,
                    "submissions": r3.status_code,
                }
                if r1.status_code >= 400:
                    info["ok"] = False
                    info["error"] = f"exams HTTP {r1.status_code}: {r1.text[:200]}"
                elif r2.status_code >= 400:
                    info["ok"] = False
                    info["error"] = f"exam_sessions HTTP {r2.status_code}: {r2.text[:200]}"
                elif r3.status_code >= 400:
                    info["ok"] = False
                    info["error"] = f"submissions HTTP {r3.status_code}: {r3.text[:200]}"
        except Exception as e:
            info["ok"] = False
            info["error"] = str(e)
    return info


@app.post("/api/admin/login")
async def admin_login(x_admin_password: Optional[str] = Header(default=None)):
    _check_admin(x_admin_password)
    return {"ok": True}


@app.post("/api/admin/parse")
async def admin_parse(
    req: ParseReq,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    questions, filtered_essays = parse_ex_test_with_stats(req.tex)
    return {
        "count": len(questions),
        "filtered_essays": filtered_essays,
        "questions": [asdict(q) for q in questions],
    }


@app.post("/api/admin/exams")
async def admin_create_exam(
    req: CreateExamReq,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    if not req.questions:
        raise HTTPException(status_code=400, detail="Đề thi phải có ít nhất 1 câu hỏi.")

    code = (req.code or "").strip().upper()
    if not code:
        code = _gen_code()
    code = "".join(c for c in code if c.isalnum() or c in "-_")
    if not code:
        code = _gen_code()

    exam = {
        "code": code,
        "title": req.title.strip() or "Đề kiểm tra",
        "duration_minutes": max(1, int(req.duration_minutes)),
        "show_explanation": bool(req.show_explanation),
        "lock_until_all_done": bool(req.lock_until_all_done),
        "shuffle_per_student": bool(req.shuffle_per_student),
        "allowed_students": req.allowed_students,
        "questions": req.questions,
    }
    try:
        saved = await save_exam(exam)
        return {"ok": True, "exam": saved, "storage": "supabase" if is_supabase_enabled() else "temp_local"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lỗi lưu đề thi: {e}")


@app.get("/api/admin/exams")
async def admin_list_exams(x_admin_password: Optional[str] = Header(default=None)):
    _check_admin(x_admin_password)
    exams = await list_exams()
    summary = [
        {
            "code": e["code"],
            "title": e["title"],
            "duration_minutes": e.get("duration_minutes", 45),
            "show_explanation": e.get("show_explanation", True),
            "question_count": len(e.get("questions", [])),
            "created_at": e.get("created_at", ""),
        }
        for e in exams
    ]
    return {"exams": summary}


@app.delete("/api/admin/exams/{code}")
async def admin_delete_exam(
    code: str,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    ok = await delete_exam(code)
    if not ok:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    return {"ok": True}


@app.get("/api/admin/exams/{code}/submissions")
async def admin_get_submissions(
    code: str,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    subs = await list_submissions(code)
    return {"submissions": subs}


@app.get("/api/admin/exams/{code}/monitor")
async def admin_monitor_exam(
    code: str,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")
    sessions = await list_sessions(code)
    return {
        "code": exam["code"],
        "title": exam["title"],
        "total_questions": len(exam.get("questions", [])),
        "sessions": sessions,
    }


@app.get("/api/exams/{code}/roster")
async def student_get_roster(code: str):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đề thi này.")
    roster = exam.get("allowed_students") or []
    return {"restricted": len(roster) > 0, "students": roster}


@app.get("/api/exams/{code}")
async def student_get_exam(code: str, student_id: Optional[str] = None):
    try:
        exam = await get_exam(code)
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Lỗi Supabase ({e.response.status_code}): {e.response.text[:200]}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lỗi đọc đề thi: {e}")
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đề thi này.")

    # Strip answers & explanations before sending to student browser
    do_shuffle = bool(exam.get("shuffle_per_student", False)) and bool((student_id or "").strip())
    sid_seed = (student_id or "").strip().upper()
    safe_questions = []
    for idx, q in enumerate(exam.get("questions", [])):
        opts = list(q.get("options", []))
        opt_order = list(range(len(opts)))
        if do_shuffle and q.get("qtype") == "MCQ" and len(opts) > 1:
            rng_opt = random.Random(f"{exam['code']}::{sid_seed}::opt::{idx}")
            rng_opt.shuffle(opt_order)
            opts = [opts[i] for i in opt_order]
        safe_questions.append(
            {
                "idx": idx,
                "qtype": q.get("qtype", "MCQ"),
                "stem": q.get("stem", ""),
                "options": opts,
                "option_order": opt_order,
                "figures": q.get("figures", []),
            }
        )

    if do_shuffle and len(safe_questions) > 1:
        rng_q = random.Random(f"{exam['code']}::{sid_seed}::q")
        rng_q.shuffle(safe_questions)

    return {
        "code": exam["code"],
        "title": exam["title"],
        "duration_minutes": exam.get("duration_minutes", 45),
        "shuffle_per_student": bool(exam.get("shuffle_per_student", False)),
        "questions": safe_questions,
    }


@app.post("/api/exams/{code}/join")
async def student_join_exam(code: str, req: JoinReq):
    try:
        exam = await get_exam(code)
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Lỗi Supabase ({e.response.status_code}): {e.response.text[:200]}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lỗi kết nối dữ liệu: {e}")
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đề thi này.")
    if not req.student_name.strip():
        raise HTTPException(status_code=400, detail="Vui lòng nhập họ và tên.")

    sid = (req.student_id or "").strip().upper()
    s_name = req.student_name.strip()
    s_class = req.student_class.strip()

    roster = exam.get("allowed_students") or []
    if roster:
        matched = next(
            (x for x in roster if (x.get("id") or "").strip().upper() == sid),
            None,
        )
        if not matched:
            raise HTTPException(
                status_code=403,
                detail="Tên/Mã học sinh của bạn không có trong danh sách lớp được phép thi!",
            )
        sid = (matched.get("id") or sid).strip().upper()
        s_name = (matched.get("name") or s_name).strip()
        s_class = (matched.get("class") or s_class).strip()
    elif not sid:
        sid = "HS-" + _gen_code(6)

    if exam.get("is_closed"):
        raise HTTPException(
            status_code=403,
            detail="Đề thi này đã được giáo viên kết thúc.",
        )

    existing = await get_session(exam["code"], sid)
    if existing and existing.get("status") == "submitted":
        raise HTTPException(
            status_code=409,
            detail=f"Mã học sinh {sid} đã nộp bài cho đề thi này rồi (Điểm: {existing.get('score')}/{existing.get('max_score')}).",
        )

    saved_sess = await upsert_session(
        {
            "exam_code": exam["code"],
            "student_id": sid,
            "student_name": s_name,
            "student_class": s_class,
            "status": "doing",
            "answered_count": existing.get("answered_count", 0) if existing else 0,
            "total_questions": len(exam.get("questions", [])),
        }
    )

    duration_sec = int(exam.get("duration_minutes", 45)) * 60
    remaining_sec = duration_sec
    started_str = (existing or saved_sess or {}).get("started_at")
    if started_str:
        try:
            started_dt = datetime.fromisoformat(str(started_str).replace("Z", "+00:00"))
            elapsed = (datetime.now(timezone.utc) - started_dt).total_seconds()
            remaining_sec = max(10, int(duration_sec - elapsed))
        except Exception:
            pass

    return {
        "ok": True,
        "student_id": sid,
        "draft_answers": (existing or {}).get("draft_answers") or {},
        "remaining_seconds": remaining_sec,
        "violation_count": int((existing or {}).get("violation_count") or 0),
    }


@app.post("/api/exams/{code}/heartbeat")
async def student_heartbeat(code: str, req: HeartbeatReq):
    sid = req.student_id.strip().upper()
    if not sid:
        return {"ok": False}
    exam = await get_exam(code)
    exam_ended = bool(exam and exam.get("is_closed"))
    existing = await get_session(code, sid)
    if not existing or existing.get("status") == "submitted":
        return {"ok": False, "exam_ended": exam_ended}
    payload = {
        "exam_code": code,
        "student_id": sid,
        "student_name": existing.get("student_name", ""),
        "student_class": existing.get("student_class", ""),
        "status": "doing",
        "answered_count": max(0, int(req.answered_count)),
        "total_questions": existing.get("total_questions", 0),
        "violation_count": max(int(existing.get("violation_count", 0)), int(req.violation_count)),
        "idle_seconds": max(0, int(req.idle_seconds)),
        "last_warning": (req.last_warning or existing.get("last_warning", ""))[:200],
    }
    if req.draft_answers is not None:
        payload["draft_answers"] = req.draft_answers
    await upsert_session(payload)
    remaining_sec = None
    if exam and existing.get("started_at"):
        try:
            duration_sec = int(exam.get("duration_minutes", 45)) * 60
            started_dt = datetime.fromisoformat(str(existing["started_at"]).replace("Z", "+00:00"))
            elapsed = (datetime.now(timezone.utc) - started_dt).total_seconds()
            remaining_sec = max(5, int(duration_sec - elapsed))
        except Exception:
            pass
    return {
        "ok": True,
        "exam_ended": exam_ended,
        "remaining_seconds": remaining_sec,
        "announcement": (exam or {}).get("announcement") or "",
    }


def grade_exam_answers(exam: Dict[str, Any], answers: Dict[str, Any]) -> Dict[str, Any]:
    """Grade student answers on a 10-point GDPT 2018 scale."""
    questions = exam.get("questions", [])
    part1_score = 0.0
    part2_score = 0.0
    part3_score = 0.0
    max_score = 0.0
    review: List[Dict[str, Any]] = []
    tf_points_table = {0: 0.0, 1: 0.1, 2: 0.25, 3: 0.5, 4: 1.0}

    for idx, q in enumerate(questions):
        qtype = q.get("qtype", "MCQ")
        user_ans = answers.get(str(idx))
        earned = 0.0
        q_max = 0.0
        is_correct = False

        if qtype == "MCQ":
            q_max = 0.25
            correct_list = q.get("correct_indices", [])
            if user_ans is not None and int(user_ans) in correct_list:
                earned = 0.25
                is_correct = True
            part1_score += earned
        elif qtype == "TF":
            q_max = 1.0
            correct_set = set(q.get("correct_indices", []))
            num_opts = len(q.get("options", [])) or 4
            matched = 0
            if isinstance(user_ans, list):
                for s_idx in range(num_opts):
                    if s_idx < len(user_ans) and user_ans[s_idx] is not None:
                        if bool(user_ans[s_idx]) == (s_idx in correct_set):
                            matched += 1
            earned = tf_points_table.get(matched, 1.0 if matched >= 4 else 0.0)
            is_correct = matched == num_opts
            part2_score += earned
        else:
            q_max = 0.25
            expected_ans = _normalize_short_ans(q.get("short_answer", ""))
            given_ans = _normalize_short_ans(str(user_ans or ""))
            if expected_ans and given_ans == expected_ans:
                earned = 0.25
                is_correct = True
            part3_score += earned

        max_score += q_max
        item_review: Dict[str, Any] = {
            "idx": idx,
            "qtype": qtype,
            "earned": round(earned, 2),
            "max": q_max,
            "is_correct": is_correct,
            "user_ans": user_ans,
            "correct_indices": q.get("correct_indices", []),
            "short_answer": q.get("short_answer", ""),
        }
        if exam.get("show_explanation", True):
            item_review["explanation"] = q.get("explanation", "")
            item_review["explanation_figures"] = q.get("explanation_figures", [])
        review.append(item_review)

    raw_max = max_score
    scale = (10.0 / raw_max) if raw_max > 0 else 1.0
    total_score = round((part1_score + part2_score + part3_score) * scale, 2)
    final_max = 10.0 if raw_max > 0 else 0.0

    if raw_max > 0 and abs(scale - 1.0) > 1e-6:
        for item_r in review:
            item_r["earned"] = round(item_r["earned"] * scale, 2)
            item_r["max"] = round(item_r["max"] * scale, 2)

    return {
        "score": total_score,
        "max_score": final_max,
        "part1_score": round(part1_score * scale, 2),
        "part2_score": round(part2_score * scale, 2),
        "part3_score": round(part3_score * scale, 2),
        "review": review,
    }


@app.post("/api/admin/exams/{code}/end")
async def admin_end_exam(
    code: str,
    x_admin_password: Optional[str] = Header(default=None),
):
    _check_admin(x_admin_password)
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy đề thi.")

    exam["is_closed"] = True
    await save_exam(exam)

    sessions = await list_sessions(exam["code"])
    auto_count = 0
    for s in sessions:
        if s.get("status") == "doing":
            draft = s.get("draft_answers") or {}
            graded = grade_exam_answers(exam, draft)
            await save_submission(
                {
                    "exam_code": exam["code"],
                    "student_id": s["student_id"],
                    "student_name": s.get("student_name", ""),
                    "student_class": s.get("student_class", ""),
                    "score": graded["score"],
                    "max_score": graded["max_score"],
                    "part1_score": graded["part1_score"],
                    "part2_score": graded["part2_score"],
                    "part3_score": graded["part3_score"],
                    "answers": draft,
                }
            )
            await upsert_session(
                {
                    "exam_code": exam["code"],
                    "student_id": s["student_id"],
                    "student_name": s.get("student_name", ""),
                    "student_class": s.get("student_class", ""),
                    "status": "submitted",
                    "answered_count": len(exam.get("questions", [])),
                    "total_questions": len(exam.get("questions", [])),
                    "score": graded["score"],
                    "max_score": graded["max_score"],
                }
            )
            auto_count += 1

    return {"ok": True, "auto_submitted_count": auto_count}


@app.post("/api/exams/{code}/submit")
async def student_submit_exam(code: str, req: SubmitReq):
    try:
        exam = await get_exam(code)
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Lỗi Supabase ({e.response.status_code}): {e.response.text[:200]}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lỗi kết nối dữ liệu: {e}")
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đề thi này.")

    if not req.student_name.strip():
        raise HTTPException(status_code=400, detail="Vui lòng nhập họ và tên.")

    sid = (req.student_id or "").strip().upper() or ("HS-" + _gen_code(6))
    if exam.get("is_closed"):
        raise HTTPException(
            status_code=403,
            detail="Đề thi này đã được giáo viên kết thúc.",
        )

    existing = await get_session(exam["code"], sid)
    if existing and existing.get("status") == "submitted":
        if exam.get("is_closed"):
            graded_saved = grade_exam_answers(exam, existing.get("draft_answers") or req.answers)
            return {"ok": True, **graded_saved}
        raise HTTPException(
            status_code=409,
            detail=f"Mã học sinh {sid} đã nộp bài cho đề thi này rồi.",
        )

    questions = exam.get("questions", [])
    graded = grade_exam_answers(exam, req.answers)

    sub_record = {
        "exam_code": exam["code"],
        "student_id": sid,
        "student_name": req.student_name.strip(),
        "student_class": req.student_class.strip(),
        "score": graded["score"],
        "max_score": graded["max_score"],
        "part1_score": graded["part1_score"],
        "part2_score": graded["part2_score"],
        "part3_score": graded["part3_score"],
        "answers": req.answers,
    }
    try:
        await save_submission(sub_record)
        await upsert_session(
            {
                "exam_code": exam["code"],
                "student_id": sid,
                "student_name": req.student_name.strip(),
                "student_class": req.student_class.strip(),
                "status": "submitted",
                "answered_count": len(questions),
                "total_questions": len(questions),
                "score": graded["score"],
                "max_score": graded["max_score"],
                "violation_count": max(int((existing or {}).get("violation_count") or 0), int(req.violation_count)),
            }
        )
    except httpx.HTTPStatusError as e:
        raise HTTPException(
            status_code=502,
            detail=f"Lỗi lưu bài làm lên Supabase ({e.response.status_code}): {e.response.text[:200]}",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Lỗi lưu bài làm: {e}")

    # Check if answers should be locked until all students finish or exam ends
    lock_mode = exam.get("lock_until_all_done", True)
    sessions = await list_sessions(exam["code"])
    any_doing = any(s.get("status") == "doing" for s in sessions)
    answers_locked = bool(lock_mode and not exam.get("is_closed") and any_doing)

    if answers_locked:
        return {
            "ok": True,
            "answers_locked": True,
            "score": graded["score"],
            "max_score": graded["max_score"],
            "part1_score": graded["part1_score"],
            "part2_score": graded["part2_score"],
            "part3_score": graded["part3_score"],
            "review": [],
        }

    return {
        "ok": True,
        "answers_locked": False,
        "score": graded["score"],
        "max_score": graded["max_score"],
        "part1_score": graded["part1_score"],
        "part2_score": graded["part2_score"],
        "part3_score": graded["part3_score"],
        "review": graded["review"],
    }


@app.get("/api/exams/{code}/review")
async def student_check_review(code: str, student_id: str):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã đề thi này.")
    sid = student_id.strip().upper()
    sess = await get_session(exam["code"], sid)
    if not sess or sess.get("status") != "submitted":
        return {"unlocked": False}

    lock_mode = exam.get("lock_until_all_done", True)
    sessions = await list_sessions(exam["code"])
    any_doing = any(s.get("status") == "doing" for s in sessions)
    if lock_mode and not exam.get("is_closed") and any_doing:
        return {"unlocked": False}

    # Find student's submitted answers
    subs = await list_submissions(exam["code"])
    my_sub = next((x for x in subs if (x.get("student_id") or "").upper() == sid), None)
    ans = (my_sub or {}).get("answers") or sess.get("draft_answers") or {}
    graded = grade_exam_answers(exam, ans)
    return {"unlocked": True, **graded}


class _VercelPathMiddleware:
    """Restore original /api/... path when Vercel rewrites to /api/index.py?__path=..."""

    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            qs = scope.get("query_string", b"").decode("latin-1")
            if "__path=" in qs:
                params = parse_qs(qs, keep_blank_values=True)
                orig = params.pop("__path", [None])[0]
                if orig:
                    restored = unquote(orig)
                    scope = dict(scope)
                    scope["path"] = restored
                    scope["raw_path"] = restored.encode("utf-8")
                    scope["query_string"] = urlencode(params, doseq=True).encode("latin-1")
        await self.asgi_app(scope, receive, send)


app = _VercelPathMiddleware(app)
fastapi_app = app.asgi_app
