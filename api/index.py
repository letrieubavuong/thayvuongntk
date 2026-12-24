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
    show_explanation: bool = False
    lock_until_all_done: bool = True
    shuffle_per_student: bool = True
    allowed_students: List[Dict[str, str]] = []
    mode: str = "exam"  # "exam" | "homework" | "game"
    assigned_at: str = ""
    due_at: str = ""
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
        "mode": req.mode if req.mode in ("exam", "homework", "game") else "exam",
        "assigned_at": req.assigned_at.strip(),
        "due_at": req.due_at.strip(),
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
    do_shuffle = bool(exam.get("shuffle_per_student", True)) and bool((student_id or "").strip())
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
        "mode": exam.get("mode", "exam"),
        "assigned_at": exam.get("assigned_at", ""),
        "due_at": exam.get("due_at", ""),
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

    if exam.get("mode") == "homework" and exam.get("due_at"):
        try:
            due_dt = datetime.fromisoformat(exam["due_at"].replace("Z", "+00:00"))
            if due_dt.tzinfo is None:
                due_dt = due_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > due_dt:
                raise HTTPException(
                    status_code=403,
                    detail=f"Bài tập về nhà này đã quá hạn nộp ({exam['due_at']}).",
                )
        except HTTPException:
            raise
        except Exception:
            pass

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
    existing_draft = dict(existing.get("draft_answers") or {})
    if req.draft_answers is not None:
        merged_draft = dict(req.draft_answers)
        if "_game" in existing_draft:
            merged_draft["_game"] = existing_draft["_game"]
        if "_teacher_alert" in existing_draft:
            merged_draft["_teacher_alert"] = existing_draft["_teacher_alert"]
        payload["draft_answers"] = merged_draft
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
        "teacher_alert": existing_draft.get("_teacher_alert"),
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
        show_exp = bool(exam.get("show_explanation", False))
        item_review: Dict[str, Any] = {
            "idx": idx,
            "qtype": qtype,
            "earned": round(earned, 2),
            "max": q_max,
            "is_correct": is_correct,
            "user_ans": user_ans,
            "correct_indices": q.get("correct_indices", []) if show_exp else [],
            "short_answer": q.get("short_answer", "") if show_exp else "",
        }
        if show_exp:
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

    if exam.get("mode") == "homework" and exam.get("due_at"):
        try:
            due_dt = datetime.fromisoformat(exam["due_at"].replace("Z", "+00:00"))
            if due_dt.tzinfo is None:
                due_dt = due_dt.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) > due_dt:
                raise HTTPException(
                    status_code=403,
                    detail=f"Bài tập về nhà này đã quá hạn nộp ({exam['due_at']}).",
                )
        except HTTPException:
            raise
        except Exception:
            pass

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
        "show_explanation": bool(exam.get("show_explanation", False)),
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
    return {"unlocked": True, "show_explanation": bool(exam.get("show_explanation", False)), **graded}


class GameAnswerReq(BaseModel):
    student_id: str
    q_idx: int
    answer: Any


class GameAttackReq(BaseModel):
    student_id: str
    target_id: str


class GameClaimRewardReq(BaseModel):
    student_id: str
    reward_type: str  # "shield" | "absorb_shield" | "attack" | "fifty_fifty"


class GameFiftyFiftyReq(BaseModel):
    student_id: str
    q_idx: int


def _default_game_state() -> Dict[str, Any]:
    return {
        "points": 0,
        "streak": 0,
        "shield": 0,
        "absorb_shield": 0,
        "attacks": 0,
        "fifty_fifty": 0,
        "pending_reward": False,
        "answered": {},
        "events": [],
    }


def _get_game_state(sess: Dict[str, Any]) -> Dict[str, Any]:
    draft = dict(sess.get("draft_answers") or {})
    g = dict(draft.get("_game") or _default_game_state())
    for k, v in _default_game_state().items():
        g.setdefault(k, v if not isinstance(v, (dict, list)) else type(v)(v))
    return g


@app.post("/api/game/{code}/answer")
async def game_answer_question(code: str, req: GameAnswerReq):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã trò chơi.")
    sid = req.student_id.strip().upper()
    sess = await get_session(exam["code"], sid)
    if not sess:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên chơi.")

    questions = exam.get("questions", [])
    if req.q_idx < 0 or req.q_idx >= len(questions):
        raise HTTPException(status_code=400, detail="Câu hỏi không hợp lệ.")

    draft = dict(sess.get("draft_answers") or {})
    g = _get_game_state(sess)
    q_key = str(req.q_idx)

    # Prevent re-answering the same question for extra points
    if q_key in g["answered"]:
        return {"ok": True, "already_answered": True, "game": g}

    # Grade single question using grade_exam_answers
    single_res = grade_exam_answers({"questions": [questions[req.q_idx]], "show_explanation": exam.get("show_explanation", True)}, {"0": req.answer})
    item = single_res["review"][0]
    is_correct = bool(item["is_correct"])
    ratio = (item["earned"] / item["max"]) if item["max"] > 0 else 0.0

    gained = 0
    reward_msg = ""
    pending_reward = False
    if ratio > 0:
        g["streak"] = int(g["streak"]) + 1
        base = int(round(200 * ratio))
        bonus = max(0, g["streak"] - 1) * 50 if is_correct else 0
        gained = base + bonus
        g["points"] = int(g["points"]) + gained

        # Streak >= 2: open Reward Choice Dialog for the student!
        if g["streak"] >= 2:
            g["pending_reward"] = True
            pending_reward = True
            reward_msg = f"🎁 Chuỗi {g['streak']} câu đúng! Hãy chọn 1 phần thưởng."
    else:
        g["streak"] = 0
        g["pending_reward"] = False

    g["answered"][q_key] = True
    draft[q_key] = req.answer
    draft["_game"] = g
    answered_cnt = len(g["answered"])
    finished = answered_cnt >= len(questions)

    sess_payload: Dict[str, Any] = {
        "exam_code": exam["code"],
        "student_id": sid,
        "student_name": sess.get("student_name", ""),
        "student_class": sess.get("student_class", ""),
        "status": "submitted" if finished else "doing",
        "answered_count": answered_cnt,
        "total_questions": len(questions),
        "draft_answers": draft,
    }

    final_grade = None
    if finished:
        clean_ans = {k: v for k, v in draft.items() if k != "_game"}
        final_grade = grade_exam_answers(exam, clean_ans)
        sess_payload["score"] = final_grade["score"]
        sess_payload["max_score"] = final_grade["max_score"]
        await save_submission({
            "exam_code": exam["code"],
            "student_id": sid,
            "student_name": sess.get("student_name", ""),
            "student_class": sess.get("student_class", ""),
            "score": final_grade["score"],
            "max_score": final_grade["max_score"],
            "part1_score": final_grade["part1_score"],
            "part2_score": final_grade["part2_score"],
            "part3_score": final_grade["part3_score"],
            "answers": clean_ans,
        })

    await upsert_session(sess_payload)

    show_exp = bool(exam.get("show_explanation", False))
    return {
        "ok": True,
        "is_correct": is_correct,
        "ratio": ratio,
        "gained": gained,
        "reward": reward_msg,
        "correct_indices": item["correct_indices"] if show_exp else [],
        "short_answer": item["short_answer"] if show_exp else "",
        "explanation": item.get("explanation", "") if show_exp else "",
        "explanation_figures": item.get("explanation_figures", []) if show_exp else [],
        "game": g,
        "finished": finished,
        "final_grade": final_grade,
    }


@app.post("/api/game/{code}/attack")
async def game_attack_player(code: str, req: GameAttackReq):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã trò chơi.")
    atk_id = req.student_id.strip().upper()
    tgt_id = req.target_id.strip().upper()
    if atk_id == tgt_id:
        raise HTTPException(status_code=400, detail="Không thể tự tấn công chính mình.")

    atk_sess = await get_session(exam["code"], atk_id)
    tgt_sess = await get_session(exam["code"], tgt_id)
    if not atk_sess or not tgt_sess:
        raise HTTPException(status_code=404, detail="Không tìm thấy người chơi.")

    atk_draft = dict(atk_sess.get("draft_answers") or {})
    tgt_draft = dict(tgt_sess.get("draft_answers") or {})
    g_atk = _get_game_state(atk_sess)
    g_tgt = _get_game_state(tgt_sess)

    if int(g_atk["attacks"]) <= 0:
        raise HTTPException(status_code=400, detail="Bạn chưa có lượt Tấn công nào!")

    g_atk["attacks"] = int(g_atk["attacks"]) - 1
    atk_name = atk_sess.get("student_name", atk_id)
    tgt_name = tgt_sess.get("student_name", tgt_id)

    if int(g_tgt["absorb_shield"]) > 0:
        g_tgt["absorb_shield"] = int(g_tgt["absorb_shield"]) - 1
        steal = min(200, int(g_atk["points"]))
        g_atk["points"] = int(g_atk["points"]) - steal
        g_tgt["points"] = int(g_tgt["points"]) + steal
        outcome = f"🧲 {tgt_name} có Khiên hấp thụ! Bạn bị cướp ngược {steal} điểm!"
        tgt_msg = f"🧲 Khiên hấp thụ đã chặn {atk_name} và cướp lại +{steal} điểm!"
    elif int(g_tgt["shield"]) > 0:
        g_tgt["shield"] = int(g_tgt["shield"]) - 1
        outcome = f"🛡️ {tgt_name} có Khiên bảo vệ! Đòn tấn công bị chặn (khiên của đối thủ đã vỡ)."
        tgt_msg = f"🛡️ Khiên bảo vệ đã đỡ đòn tấn công từ {atk_name}!"
    else:
        steal = min(200, int(g_tgt["points"]))
        g_tgt["points"] = int(g_tgt["points"]) - steal
        g_atk["points"] = int(g_atk["points"]) + steal
        outcome = f"⚔️ Tấn công thành công! Cướp được +{steal} điểm từ {tgt_name}!"
        tgt_msg = f"💥 Bạn vừa bị {atk_name} tấn công cướp mất {steal} điểm!"

    g_atk["events"] = ([outcome] + list(g_atk["events"]))[:6]
    g_tgt["events"] = ([tgt_msg] + list(g_tgt["events"]))[:6]
    atk_draft["_game"] = g_atk
    tgt_draft["_game"] = g_tgt

    await upsert_session({
        "exam_code": exam["code"],
        "student_id": atk_id,
        "student_name": atk_name,
        "student_class": atk_sess.get("student_class", ""),
        "status": atk_sess.get("status", "doing"),
        "answered_count": atk_sess.get("answered_count", 0),
        "total_questions": atk_sess.get("total_questions", 0),
        "draft_answers": atk_draft,
    })
    await upsert_session({
        "exam_code": exam["code"],
        "student_id": tgt_id,
        "student_name": tgt_name,
        "student_class": tgt_sess.get("student_class", ""),
        "status": tgt_sess.get("status", "doing"),
        "answered_count": tgt_sess.get("answered_count", 0),
        "total_questions": tgt_sess.get("total_questions", 0),
        "draft_answers": tgt_draft,
    })

    return {"ok": True, "message": outcome, "game": g_atk}


@app.post("/api/game/{code}/claim-reward")
async def game_claim_reward(code: str, req: GameClaimRewardReq):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã trò chơi.")
    sid = req.student_id.strip().upper()
    sess = await get_session(exam["code"], sid)
    if not sess:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên chơi.")

    draft = dict(sess.get("draft_answers") or {})
    g = _get_game_state(sess)
    if not g.get("pending_reward"):
        raise HTTPException(status_code=400, detail="Bạn chưa có phần thưởng nào đang chờ chọn.")

    rtype = req.reward_type.strip()
    labels = {
        "shield": ("shield", "🛡️ Đã nhận Khiên bảo vệ!"),
        "absorb_shield": ("absorb_shield", "🧲 Đã nhận Khiên hấp thụ!"),
        "attack": ("attacks", "⚔️ Đã nhận 1 lượt Tấn công!"),
        "fifty_fifty": ("fifty_fifty", "💡 Đã nhận trợ giúp 50:50!"),
    }
    if rtype not in labels:
        raise HTTPException(status_code=400, detail="Loại phần thưởng không hợp lệ.")
    field, msg = labels[rtype]
    g[field] = int(g.get(field, 0)) + 1
    g["pending_reward"] = False
    g["events"] = ([msg] + list(g["events"]))[:6]
    draft["_game"] = g

    await upsert_session({
        "exam_code": exam["code"],
        "student_id": sid,
        "student_name": sess.get("student_name", ""),
        "student_class": sess.get("student_class", ""),
        "status": sess.get("status", "doing"),
        "answered_count": sess.get("answered_count", 0),
        "total_questions": sess.get("total_questions", 0),
        "draft_answers": draft,
    })
    return {"ok": True, "message": msg, "game": g}


@app.post("/api/game/{code}/use-fifty-fifty")
async def game_use_fifty_fifty(code: str, req: GameFiftyFiftyReq):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã trò chơi.")
    sid = req.student_id.strip().upper()
    sess = await get_session(exam["code"], sid)
    if not sess:
        raise HTTPException(status_code=404, detail="Không tìm thấy phiên chơi.")

    questions = exam.get("questions", [])
    if req.q_idx < 0 or req.q_idx >= len(questions):
        raise HTTPException(status_code=400, detail="Câu hỏi không hợp lệ.")
    q = questions[req.q_idx]
    if q.get("qtype") != "MCQ":
        raise HTTPException(status_code=400, detail="50:50 chỉ dùng cho câu trắc nghiệm 4 lựa chọn.")

    draft = dict(sess.get("draft_answers") or {})
    g = _get_game_state(sess)
    if int(g.get("fifty_fifty", 0)) <= 0:
        raise HTTPException(status_code=400, detail="Bạn không có lượt 50:50 nào.")

    correct_set = set(q.get("correct_indices", []))
    wrong_indices = [i for i in range(len(q.get("options", []))) if i not in correct_set]
    random.shuffle(wrong_indices)
    eliminated = wrong_indices[:2]

    g["fifty_fifty"] = int(g["fifty_fifty"]) - 1
    draft["_game"] = g
    await upsert_session({
        "exam_code": exam["code"],
        "student_id": sid,
        "student_name": sess.get("student_name", ""),
        "student_class": sess.get("student_class", ""),
        "status": sess.get("status", "doing"),
        "answered_count": sess.get("answered_count", 0),
        "total_questions": sess.get("total_questions", 0),
        "draft_answers": draft,
    })
    return {"ok": True, "eliminated_indices": eliminated, "game": g}


@app.get("/api/game/{code}/state")
async def game_get_state(code: str, student_id: str = ""):
    exam = await get_exam(code)
    if not exam:
        raise HTTPException(status_code=404, detail="Không tìm thấy mã trò chơi.")
    sessions = await list_sessions(exam["code"])
    sid = student_id.strip().upper()
    my_game = _default_game_state()
    my_alert = None
    players = []
    for s in sessions:
        g = _get_game_state(s)
        if (s.get("student_id") or "").upper() == sid:
            my_game = g
            my_alert = (s.get("draft_answers") or {}).get("_teacher_alert")
        players.append({
            "student_id": s.get("student_id", ""),
            "student_name": s.get("student_name", ""),
            "points": g["points"],
            "streak": g["streak"],
            "answered_count": s.get("answered_count", 0),
            "total_questions": s.get("total_questions", 0),
            "status": s.get("status", "doing"),
        })
    players.sort(key=lambda x: x["points"], reverse=True)
    return {
        "ok": True,
        "game": my_game,
        "players": players,
        "exam_ended": bool(exam.get("is_closed")),
        "teacher_alert": my_alert,
        "announcement": exam.get("announcement") or "",
    }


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
