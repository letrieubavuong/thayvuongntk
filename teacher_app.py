"""
Desktop App hiện đại cho Giáo viên — THẦY VƯƠNG NTK
Chạy giao diện HTML/CSS/KaTeX/TikZ hiện đại bên trong cửa sổ Desktop (pywebview)
và kết nối trực tiếp tới Supabase + TeX Live trên máy.
"""

from __future__ import annotations

import io
import json
import random
import socket
import sys
import threading
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
API_DIR = BASE_DIR / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from ex_test_parser import parse_ex_test_with_stats
from index import grade_exam_answers

CONFIG_PATH = BASE_DIR / "teacher_config.json"
UI_PATH = BASE_DIR / "teacher_ui.html"
DEFAULT_SUPABASE_URL = "https://xrznxecvefgxljqcoldc.supabase.co"
DEFAULT_WEB_URL = "https://thayvuongntk.vercel.app"


def load_config() -> Dict[str, str]:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "supabase_url": DEFAULT_SUPABASE_URL,
        "supabase_key": "",
        "web_url": DEFAULT_WEB_URL,
    }


def save_config(cfg: Dict[str, str]) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


class SupabaseClient:
    def __init__(self, url: str, key: str):
        u = url.strip().strip('"').strip("'").rstrip("/")
        if u and not u.startswith(("http://", "https://")):
            u = "https://" + u
        self.url = u
        self.key = key.strip().strip('"').strip("'")

    def _headers(self, prefer: str = "return=representation") -> Dict[str, str]:
        h = {
            "apikey": self.key,
            "Content-Type": "application/json",
            "Prefer": prefer,
        }
        if self.key.startswith("eyJ"):
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def is_ready(self) -> bool:
        return bool(self.url and self.key)

    def test_connection(self) -> None:
        with httpx.Client(timeout=10) as c:
            r = c.get(f"{self.url}/rest/v1/exams", headers=self._headers(), params={"select": "code", "limit": "1"})
            r.raise_for_status()

    def _post_with_column_fallback(
        self, table: str, payload: Dict[str, Any], optional_cols: tuple[str, ...], timeout: int = 15
    ) -> None:
        data = dict(payload)
        with httpx.Client(timeout=timeout) as c:
            headers = self._headers("resolution=merge-duplicates,return=representation")
            r = c.post(f"{self.url}/rest/v1/{table}", headers=headers, json=data)
            for _ in range(len(optional_cols)):
                if r.status_code != 400:
                    break
                err_txt = r.text
                removed = False
                for col in optional_cols:
                    if col in data and col in err_txt:
                        data.pop(col, None)
                        removed = True
                        break
                if not removed:
                    break
                r = c.post(f"{self.url}/rest/v1/{table}", headers=headers, json=data)
            if r.status_code >= 400:
                raise RuntimeError(f"Supabase HTTP {r.status_code}: {r.text[:300]}")

    def save_exam(self, exam: Dict[str, Any]) -> None:
        self._post_with_column_fallback(
            "exams",
            exam,
            ("shuffle_per_student", "lock_until_all_done", "is_closed", "announcement", "allowed_students", "mode", "assigned_at", "due_at"),
            timeout=30,
        )

    def list_exams(self) -> List[Dict[str, Any]]:
        with httpx.Client(timeout=15) as c:
            r = c.get(
                f"{self.url}/rest/v1/exams",
                headers=self._headers(),
                params={"select": "code,title,duration_minutes,created_at,mode,assigned_at,due_at", "order": "created_at.desc"},
            )
            if r.status_code == 400:
                r = c.get(
                    f"{self.url}/rest/v1/exams",
                    headers=self._headers(),
                    params={"select": "code,title,duration_minutes,created_at", "order": "created_at.desc"},
                )
            r.raise_for_status()
            return r.json()

    def get_exam(self, code: str) -> Optional[Dict[str, Any]]:
        with httpx.Client(timeout=15) as c:
            r = c.get(
                f"{self.url}/rest/v1/exams",
                headers=self._headers(),
                params={"code": f"eq.{code}", "select": "*"},
            )
            r.raise_for_status()
            rows = r.json()
            return rows[0] if rows else None

    def delete_exam(self, code: str) -> None:
        with httpx.Client(timeout=15) as c:
            r = c.delete(
                f"{self.url}/rest/v1/exams",
                headers=self._headers(),
                params={"code": f"eq.{code}"},
            )
            r.raise_for_status()

    def list_sessions(self, code: str) -> List[Dict[str, Any]]:
        with httpx.Client(timeout=15) as c:
            r = c.get(
                f"{self.url}/rest/v1/exam_sessions",
                headers=self._headers(),
                params={"exam_code": f"eq.{code}", "order": "last_seen_at.desc"},
            )
            r.raise_for_status()
            return r.json()

    def list_submissions(self, code: str) -> List[Dict[str, Any]]:
        with httpx.Client(timeout=15) as c:
            r = c.get(
                f"{self.url}/rest/v1/submissions",
                headers=self._headers(),
                params={"exam_code": f"eq.{code}", "order": "submitted_at.desc"},
            )
            r.raise_for_status()
            return r.json()

    def save_submission(self, sub: Dict[str, Any]) -> None:
        with httpx.Client(timeout=15) as c:
            r = c.post(f"{self.url}/rest/v1/submissions", headers=self._headers(), json=sub)
            r.raise_for_status()

    def update_submission(self, sub_id: Any, data: Dict[str, Any]) -> None:
        with httpx.Client(timeout=15) as c:
            r = c.patch(
                f"{self.url}/rest/v1/submissions",
                headers=self._headers(),
                params={"id": f"eq.{sub_id}"},
                json=data,
            )
            r.raise_for_status()

    def upsert_session(self, sess: Dict[str, Any]) -> None:
        self._post_with_column_fallback(
            "exam_sessions",
            sess,
            ("violation_count", "idle_seconds", "last_warning", "draft_answers"),
            timeout=15,
        )

    def reset_student(self, code: str, student_id: str) -> None:
        with httpx.Client(timeout=15) as c:
            r1 = c.delete(
                f"{self.url}/rest/v1/exam_sessions",
                headers=self._headers(),
                params={"exam_code": f"eq.{code}", "student_id": f"eq.{student_id}"},
            )
            r1.raise_for_status()
            r2 = c.delete(
                f"{self.url}/rest/v1/submissions",
                headers=self._headers(),
                params={"exam_code": f"eq.{code}", "student_id": f"eq.{student_id}"},
            )
            r2.raise_for_status()


def _get_client() -> SupabaseClient:
    cfg = load_config()
    return SupabaseClient(cfg.get("supabase_url", DEFAULT_SUPABASE_URL), cfg.get("supabase_key", ""))


local_app = FastAPI(title="THAY VUONG NTK Desktop Backend")


class ConfigReq(BaseModel):
    supabase_url: str
    supabase_key: str
    web_url: str


class ParseReq(BaseModel):
    tex: str
    base_dir: Optional[str] = None


class PublishReq(BaseModel):
    base_code: str = ""
    base_title: str = "Đề kiểm tra"
    duration_minutes: int = 45
    show_explanation: bool = False
    lock_until_all_done: bool = True
    shuffle_per_student: bool = True
    allowed_students: List[Dict[str, str]] = []
    mode: str = "exam"
    assigned_at: str = ""
    due_at: str = ""
    sets: List[List[Dict[str, Any]]]


@local_app.get("/")
async def ui_home():
    return FileResponse(str(UI_PATH))


@local_app.get("/local/config")
async def get_cfg():
    return load_config()


@local_app.post("/local/config")
async def set_cfg(req: ConfigReq):
    cfg = {
        "supabase_url": req.supabase_url.strip(),
        "supabase_key": req.supabase_key.strip(),
        "web_url": req.web_url.strip().rstrip("/") or DEFAULT_WEB_URL,
    }
    save_config(cfg)
    try:
        c = _get_client()
        if not c.is_ready():
            return {"ok": False, "error": "Chưa nhập Secret Key."}
        c.test_connection()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@local_app.get("/local/test-conn")
async def test_conn():
    try:
        c = _get_client()
        if not c.is_ready():
            return {"ok": False, "error": "Chưa nhập Secret Key"}
        c.test_connection()
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@local_app.post("/local/parse")
async def parse_tex(req: ParseReq):
    qs, essays = parse_ex_test_with_stats(req.tex, base_dir=req.base_dir)
    return {"questions": [asdict(q) for q in qs], "filtered_essays": essays}


@local_app.post("/local/pick-tex")
async def pick_tex_file():
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askopenfilename(filetypes=[("LaTeX ex_test", "*.tex *.txt"), ("All files", "*.*")])
    root.destroy()
    if not path:
        return {"ok": False}
    p = Path(path)
    return {
        "ok": True,
        "title": p.stem,
        "base_dir": str(p.parent),
        "tex": p.read_text(encoding="utf-8", errors="replace"),
    }


@local_app.post("/local/pick-roster-excel")
async def pick_roster_excel():
    import csv
    import tkinter as tk
    from tkinter import filedialog
    from openpyxl import load_workbook

    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askopenfilename(filetypes=[("Excel / CSV", "*.xlsx *.csv"), ("All files", "*.*")])
    root.destroy()
    if not path:
        return {"ok": False}

    p = Path(path)
    rows: List[List[str]] = []
    if p.suffix.lower() == ".csv":
        with open(p, "r", encoding="utf-8-sig", errors="replace") as f:
            for r in csv.reader(f):
                rows.append([str(x or "").strip() for x in r])
    else:
        wb = load_workbook(str(p), read_only=True, data_only=True)
        ws = wb.active
        for r in ws.iter_rows(values_only=True):
            rows.append([str(x or "").strip() for x in r])

    students: List[Dict[str, str]] = []
    for idx, cols in enumerate(rows):
        non_empty = [c for c in cols if c]
        if not non_empty:
            continue
        first_low = non_empty[0].lower()
        if idx == 0 and any(k in first_low for k in ("họ", "tên", "mã", "stt", "name", "id")):
            continue
        if len(non_empty) == 1:
            students.append({"id": f"HS{len(students)+1:02d}", "name": non_empty[0], "class": ""})
        elif len(non_empty) == 2:
            if len(non_empty[0]) <= 12 and any(ch.isdigit() for ch in non_empty[0]):
                students.append({"id": non_empty[0].upper(), "name": non_empty[1], "class": ""})
            else:
                students.append({"id": f"HS{len(students)+1:02d}", "name": non_empty[0], "class": non_empty[1]})
        else:
            if non_empty[0].isdigit() and len(non_empty) >= 3:
                if len(non_empty) >= 4:
                    students.append({"id": non_empty[1].upper(), "name": non_empty[2], "class": non_empty[3]})
                else:
                    students.append({"id": f"HS{int(non_empty[0]):02d}", "name": non_empty[1], "class": non_empty[2]})
            else:
                students.append({"id": non_empty[0].upper(), "name": non_empty[1], "class": non_empty[2]})

    return {"ok": True, "students": students}


class UpdateRosterReq(BaseModel):
    allowed_students: List[Dict[str, str]] = []


@local_app.post("/local/update-roster/{code}")
async def update_exam_roster(code: str, req: UpdateRosterReq):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    exam["allowed_students"] = req.allowed_students
    c.save_exam(exam)
    return {"ok": True, "count": len(req.allowed_students)}


@local_app.post("/local/publish")
async def publish_sets(req: PublishReq):
    c = _get_client()
    if not c.is_ready():
        return {"ok": False, "error": "Vui lòng vào mục 'Kết nối Supabase' nhập Secret Key trước."}
    cfg = load_config()
    web_url = cfg.get("web_url", DEFAULT_WEB_URL).rstrip("/") or DEFAULT_WEB_URL
    base_code = req.base_code.strip().upper() or "".join(
        random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(5)
    )
    links = []
    try:
        for i, qs in enumerate(req.sets):
            if not qs:
                continue
            code = f"{base_code}-0{i + 1}" if len(req.sets) > 1 else base_code
            title = f"{req.base_title} (Mã {i + 1})" if len(req.sets) > 1 else req.base_title
            clean_qs = [{k: v for k, v in q.items() if k != "_uid"} for q in qs]
            c.save_exam({
                "code": code,
                "title": title,
                "duration_minutes": max(1, int(req.duration_minutes)),
                "show_explanation": bool(req.show_explanation),
                "lock_until_all_done": bool(req.lock_until_all_done),
                "shuffle_per_student": bool(req.shuffle_per_student),
                "allowed_students": req.allowed_students,
                "mode": req.mode if req.mode in ("exam", "homework", "game") else "exam",
                "assigned_at": req.assigned_at.strip(),
                "due_at": req.due_at.strip(),
                "questions": clean_qs,
            })
            links.append({"code": code, "url": f"{web_url}/?code={code}"})
        return {"ok": True, "links": links}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@local_app.get("/local/exams")
async def get_exams():
    c = _get_client()
    if not c.is_ready():
        return {"codes": [], "exams": []}
    exams = c.list_exams()
    return {"codes": [e["code"] for e in exams], "exams": exams}


@local_app.get("/local/exam-detail/{code}")
async def get_exam_detail(code: str):
    exam = _get_client().get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    cfg = load_config()
    web_url = cfg.get("web_url", DEFAULT_WEB_URL).rstrip("/") or DEFAULT_WEB_URL
    return {"ok": True, "exam": exam, "student_url": f"{web_url}/?code={code}"}


class RegradeReq(BaseModel):
    questions: List[Dict[str, Any]]


@local_app.post("/local/regrade/{code}")
async def regrade_exam(code: str, req: RegradeReq):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}

    exam["questions"] = req.questions
    c.save_exam(exam)

    subs = c.list_submissions(code)
    updated_count = 0
    for s in subs:
        ans = s.get("answers") or {}
        graded = grade_exam_answers(exam, ans)
        if s.get("id") is not None:
            c.update_submission(
                s["id"],
                {
                    "score": graded["score"],
                    "max_score": graded["max_score"],
                    "part1_score": graded["part1_score"],
                    "part2_score": graded["part2_score"],
                    "part3_score": graded["part3_score"],
                },
            )
        if s.get("student_id"):
            try:
                c.upsert_session(
                    {
                        "exam_code": exam["code"],
                        "student_id": s["student_id"],
                        "student_name": s.get("student_name", ""),
                        "student_class": s.get("student_class", ""),
                        "status": "submitted",
                        "answered_count": len(req.questions),
                        "total_questions": len(req.questions),
                        "score": graded["score"],
                        "max_score": graded["max_score"],
                    }
                )
            except Exception:
                pass
        updated_count += 1

    return {"ok": True, "regraded_count": updated_count}


@local_app.delete("/local/exams/{code}")
async def del_exam(code: str):
    _get_client().delete_exam(code)
    return {"ok": True}


@local_app.get("/local/monitor/{code}")
async def monitor_exam(code: str):
    c = _get_client()
    exam = c.get_exam(code) or {}
    sessions = c.list_sessions(code)
    subs = c.list_submissions(code)
    sub_ans_by_sid = {(x.get("student_id") or "").upper(): (x.get("answers") or {}) for x in subs}
    questions = exam.get("questions", [])
    letters = ["A", "B", "C", "D", "E", "F"]

    for s in sessions:
        sid = (s.get("student_id") or "").upper()
        draft = s.get("draft_answers") or {}
        ans = sub_ans_by_sid.get(sid) or {k: v for k, v in draft.items() if k != "_game"}
        wrong_list = []
        if questions and ans:
            # For doing students, only check questions they have already answered
            is_sub = s.get("status") == "submitted"
            graded = grade_exam_answers(exam, ans)
            for item in graded["review"]:
                qi = item["idx"]
                if not is_sub and str(qi) not in ans:
                    continue
                if not item["is_correct"]:
                    q = questions[qi]
                    qt = q.get("qtype", "MCQ")
                    ua = item.get("user_ans")
                    if qt == "MCQ":
                        u_str = letters[int(ua)] if ua is not None and int(ua) < len(letters) else "(Trống)"
                        c_idx = (item.get("correct_indices") or [0])[0]
                        c_str = letters[c_idx] if c_idx < len(letters) else str(c_idx + 1)
                    elif qt == "TF":
                        u_str = "Đ/S chưa đủ"
                        c_str = " ".join(f"{chr(97+i)}:{'Đ' if i in item.get('correct_indices', []) else 'S'}" for i in range(len(q.get("options", []))))
                    else:
                        u_str = str(ua or "(Trống)")
                        c_str = str(item.get("short_answer", ""))
                    wrong_list.append({"q_num": qi + 1, "user_ans": u_str, "correct_ans": c_str})
        s["wrong_details"] = wrong_list

    return {
        "sessions": sessions,
        "mode": exam.get("mode", "exam"),
        "assigned_at": exam.get("assigned_at", ""),
        "due_at": exam.get("due_at", ""),
        "allowed_count": len(exam.get("allowed_students") or []),
    }


@local_app.post("/local/reset-student/{code}/{student_id}")
async def reset_student(code: str, student_id: str):
    _get_client().reset_student(code.strip().upper(), student_id.strip().upper())
    return {"ok": True}


class AddTimeReq(BaseModel):
    extra_minutes: int = 5


@local_app.post("/local/add-time/{code}")
async def add_exam_time(code: str, req: AddTimeReq):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    extra = max(1, int(req.extra_minutes))
    new_dur = int(exam.get("duration_minutes", 45)) + extra
    exam["duration_minutes"] = new_dur
    c.save_exam(exam)
    return {"ok": True, "duration_minutes": new_dur}


class AnnounceReq(BaseModel):
    message: str = ""


@local_app.post("/local/announce/{code}")
async def announce_exam(code: str, req: AnnounceReq):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    exam["announcement"] = req.message.strip()
    c.save_exam(exam)
    return {"ok": True, "announcement": exam["announcement"]}


class WarnStudentReq(BaseModel):
    student_id: str = "ALL"
    teacher_name: str = "Thầy Vương NTK"
    message: str


@local_app.post("/local/warn-student/{code}")
async def warn_student(code: str, req: WarnStudentReq):
    import uuid

    c = _get_client()
    sessions = c.list_sessions(code)
    target_sid = req.student_id.strip().upper()
    alert_obj = {
        "id": uuid.uuid4().hex[:8],
        "teacher": req.teacher_name.strip() or "Thầy Vương NTK",
        "message": req.message.strip(),
    }
    sent = 0
    for s in sessions:
        sid = (s.get("student_id") or "").upper()
        if target_sid == "ALL" or sid == target_sid:
            draft = dict(s.get("draft_answers") or {})
            draft["_teacher_alert"] = alert_obj
            c.upsert_session({
                "exam_code": code.strip().upper(),
                "student_id": sid,
                "student_name": s.get("student_name", ""),
                "student_class": s.get("student_class", ""),
                "status": s.get("status", "doing"),
                "answered_count": s.get("answered_count", 0),
                "total_questions": s.get("total_questions", 0),
                "draft_answers": draft,
            })
            sent += 1
    return {"ok": True, "sent_count": sent}


@local_app.post("/local/reopen-exam/{code}")
async def reopen_exam(code: str):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    exam["is_closed"] = False
    exam["announcement"] = ""
    c.save_exam(exam)
    return {"ok": True}


class CloneReq(BaseModel):
    new_code: str = ""
    new_title: str = ""
    mode: str = ""
    assigned_at: str = ""
    due_at: str = ""


@local_app.post("/local/clone-exam/{code}")
async def clone_exam(code: str, req: CloneReq):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi gốc."}
    new_code = "".join(ch for ch in req.new_code.strip().upper() if ch.isalnum() or ch in "-_")
    if not new_code:
        new_code = f"{exam['code']}-{''.join(random.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(3))}"
    new_title = req.new_title.strip() or f"{exam.get('title', 'Đề thi')} ({new_code})"
    target_mode = req.mode if req.mode in ("exam", "homework", "game") else exam.get("mode", "exam")
    c.save_exam({
        "code": new_code,
        "title": new_title,
        "duration_minutes": exam.get("duration_minutes", 45),
        "show_explanation": exam.get("show_explanation", False),
        "lock_until_all_done": exam.get("lock_until_all_done", True),
        "shuffle_per_student": exam.get("shuffle_per_student", True),
        "allowed_students": exam.get("allowed_students", []),
        "mode": target_mode,
        "assigned_at": req.assigned_at.strip(),
        "due_at": req.due_at.strip(),
        "is_closed": False,
        "announcement": "",
        "questions": exam.get("questions", []),
    })
    cfg = load_config()
    web_url = cfg.get("web_url", DEFAULT_WEB_URL).rstrip("/") or DEFAULT_WEB_URL
    return {"ok": True, "new_code": new_code, "student_url": f"{web_url}/?code={new_code}"}


@local_app.post("/local/end-exam/{code}")
async def end_exam(code: str):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    exam["is_closed"] = True
    try:
        c.save_exam(exam)
    except Exception:
        # Fallback if is_closed column hasn't been added via SQL yet
        exam.pop("is_closed", None)
        c.save_exam(exam)

    sessions = c.list_sessions(code)
    auto_count = 0
    for s in sessions:
        if s.get("status") == "doing":
            draft = s.get("draft_answers") or {}
            graded = grade_exam_answers(exam, draft)
            c.save_submission({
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
            })
            c.upsert_session({
                "exam_code": exam["code"],
                "student_id": s["student_id"],
                "student_name": s.get("student_name", ""),
                "student_class": s.get("student_class", ""),
                "status": "submitted",
                "answered_count": len(exam.get("questions", [])),
                "total_questions": len(exam.get("questions", [])),
                "score": graded["score"],
                "max_score": graded["max_score"],
            })
            auto_count += 1
    return {"ok": True, "auto_submitted_count": auto_count}


@local_app.get("/local/scores/{code}")
async def get_scores(code: str):
    subs = _get_client().list_submissions(code)
    return {"submissions": subs}


@local_app.get("/local/wrong-analysis/{code}")
async def get_wrong_analysis(code: str):
    c = _get_client()
    exam = c.get_exam(code)
    if not exam:
        return {"ok": False, "error": "Không tìm thấy đề thi."}
    subs = c.list_submissions(code)
    questions = exam.get("questions", [])
    total_subs = len(subs)

    q_stats: List[Dict[str, Any]] = [
        {
            "idx": i,
            "qtype": q.get("qtype", "MCQ"),
            "stem": q.get("stem", ""),
            "options": q.get("options", []),
            "correct_indices": q.get("correct_indices", []),
            "short_answer": q.get("short_answer", ""),
            "explanation": q.get("explanation", ""),
            "figures": q.get("figures", []),
            "wrong_count": 0,
            "total_count": total_subs,
            "wrong_students": [],
        }
        for i, q in enumerate(questions)
    ]

    student_wrong_map: List[Dict[str, Any]] = []
    for s_idx, s in enumerate(subs):
        graded = grade_exam_answers(exam, s.get("answers") or {})
        wrong_items = []
        for item in graded["review"]:
            q_i = item["idx"]
            if not item["is_correct"] and q_i < len(q_stats):
                q_stats[q_i]["wrong_count"] += 1
                q_stats[q_i]["wrong_students"].append({
                    "student_id": s.get("student_id", ""),
                    "student_name": s.get("student_name", ""),
                    "student_class": s.get("student_class", ""),
                    "user_ans": item.get("user_ans"),
                    "earned": item.get("earned", 0),
                    "max": item.get("max", 0),
                })
                wrong_items.append({
                    "idx": q_i,
                    "qtype": item["qtype"],
                    "user_ans": item.get("user_ans"),
                    "earned": item.get("earned", 0),
                    "max": item.get("max", 0),
                })
        student_wrong_map.append({
            "sub_idx": s_idx,
            "student_id": s.get("student_id", ""),
            "student_name": s.get("student_name", ""),
            "student_class": s.get("student_class", ""),
            "score": s.get("score", 0),
            "max_score": s.get("max_score", 10),
            "wrong_count": len(wrong_items),
            "wrong_items": wrong_items,
        })

    return {
        "ok": True,
        "total_submissions": total_subs,
        "question_stats": q_stats,
        "student_wrong_map": student_wrong_map,
    }


@local_app.get("/local/export-excel/{code}")
async def export_excel(code: str):
    subs = _get_client().list_submissions(code)
    wb = Workbook()
    ws = wb.active
    ws.title = f"Diem_{code}"
    headers = ["Mã HS", "Họ và tên", "Lớp", "Phần I", "Phần II", "Phần III", "Tổng điểm", "Thang điểm"]
    ws.append(headers)
    fill = PatternFill(start_color="4F46E5", end_color="4F46E5", fill_type="solid")
    font = Font(bold=True, color="FFFFFF")
    for i in range(1, len(headers) + 1):
        ws.cell(1, i).fill = fill
        ws.cell(1, i).font = font
    for s in subs:
        ws.append([
            s.get("student_id", ""),
            s.get("student_name", ""),
            s.get("student_class", ""),
            s.get("part1_score", 0),
            s.get("part2_score", 0),
            s.get("part3_score", 0),
            s.get("score", 0),
            s.get("max_score", 10),
        ])
    buf = io.BytesIO()
    wb.save(buf)
    return Response(
        content=buf.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="Bang_diem_{code}.xlsx"'},
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"
    server = threading.Thread(
        target=lambda: uvicorn.run(local_app, host="127.0.0.1", port=port, log_level="warning"),
        daemon=True,
    )
    server.start()

    try:
        import webview

        webview.create_window(
            "THẦY VƯƠNG NTK — App Giáo Viên",
            url,
            width=1340,
            height=840,
            min_size=(1024, 680),
        )
        webview.start()
    except Exception:
        webbrowser.open(url)
        input("Nhấn Enter để thoát...")


if __name__ == "__main__":
    main()
