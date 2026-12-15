"""
Desktop App cho Giáo viên — THẦY VƯƠNG NTK
- Phân tích file .tex chuẩn ex_test, tự động lọc tự luận & biên dịch hình TikZ SVG trên máy
- Chia cấu trúc thang 10 điểm, tạo nhiều mã đề không trùng câu, bỏ & đổi câu thay thế
- Đẩy thẳng đề thi lên Supabase để học sinh thi trên Web Vercel
- Theo dõi học sinh làm bài trực tiếp & xuất bảng điểm Excel (.xlsx)
"""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import threading
import tkinter as tk
import webbrowser
from dataclasses import asdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any, Dict, List, Optional

import httpx
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

BASE_DIR = Path(__file__).resolve().parent
API_DIR = BASE_DIR / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from ex_test_parser import parse_ex_test_with_stats

CONFIG_PATH = BASE_DIR / "teacher_config.json"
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

    def save_exam(self, exam: Dict[str, Any]) -> None:
        with httpx.Client(timeout=30) as c:
            r = c.post(
                f"{self.url}/rest/v1/exams",
                headers=self._headers("resolution=merge-duplicates,return=representation"),
                json=exam,
            )
            r.raise_for_status()

    def list_exams(self) -> List[Dict[str, Any]]:
        with httpx.Client(timeout=15) as c:
            r = c.get(
                f"{self.url}/rest/v1/exams",
                headers=self._headers(),
                params={"select": "code,title,duration_minutes,created_at,questions", "order": "created_at.desc"},
            )
            r.raise_for_status()
            return r.json()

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


class TeacherApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("THẦY VƯƠNG NTK — App Giáo Viên (ex_test → Web Thi Online)")
        self.geometry("1220x780")
        self.minsize(1020, 680)

        self.cfg = load_config()
        self.all_questions: List[Dict[str, Any]] = []
        self.excluded_uids: set[int] = set()
        self.exam_sets: List[List[Dict[str, Any]]] = []
        self.active_set_idx = 0
        self.monitor_running = False
        self.current_subs: List[Dict[str, Any]] = []

        self._setup_style()
        self._build_ui()

    def _setup_style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TNotebook.Tab", padding=(14, 8), font=("Segoe UI", 10, "bold"))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"))
        style.configure("Treeview", rowheight=26, font=("Segoe UI", 9))
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"))

    def _client(self) -> SupabaseClient:
        return SupabaseClient(self.var_supa_url.get(), self.var_supa_key.get())

    def _build_ui(self):
        # Top Header
        top = tk.Frame(self, bg="#312e81", padx=16, pady=10)
        top.pack(fill="x")
        tk.Label(
            top,
            text="👨‍🏫 THẦY VƯƠNG NTK — APP QUẢN LÝ ĐỀ THI & THEO DÕI HỌC SINH",
            bg="#312e81",
            fg="#ffffff",
            font=("Segoe UI", 13, "bold"),
        ).pack(side="left")
        self.lbl_conn = tk.Label(
            top, text="Chưa kiểm tra kết nối", bg="#4338ca", fg="#e0e7ff", padx=10, pady=4, font=("Segoe UI", 9, "bold")
        )
        self.lbl_conn.pack(side="right")

        # Notebook Tabs
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=12, pady=10)

        self.tab_create = ttk.Frame(self.nb)
        self.tab_monitor = ttk.Frame(self.nb)
        self.tab_scores = ttk.Frame(self.nb)
        self.tab_settings = ttk.Frame(self.nb)

        self.nb.add(self.tab_create, text="📝 Soạn & Xuất bản đề")
        self.nb.add(self.tab_monitor, text="👁️ Theo dõi trực tiếp")
        self.nb.add(self.tab_scores, text="📊 Bảng điểm & Excel")
        self.nb.add(self.tab_settings, text="⚙️ Kết nối Supabase")

        self._build_settings_tab()
        self._build_create_tab()
        self._build_monitor_tab()
        self._build_scores_tab()

        if self.cfg.get("supabase_key"):
            self.after(300, self._check_conn_async)

    # ---------------- TAB 4: SETTINGS ----------------
    def _build_settings_tab(self):
        f = ttk.Frame(self.tab_settings, padding=20)
        f.pack(fill="both", expand=True)

        ttk.Label(f, text="Cấu hình kết nối trực tiếp tới Supabase & Web Vercel", font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(0, 12))

        self.var_supa_url = tk.StringVar(value=self.cfg.get("supabase_url", DEFAULT_SUPABASE_URL))
        self.var_supa_key = tk.StringVar(value=self.cfg.get("supabase_key", ""))
        self.var_web_url = tk.StringVar(value=self.cfg.get("web_url", DEFAULT_WEB_URL))

        for label, var, show in [
            ("Supabase Project URL:", self.var_supa_url, ""),
            ("Supabase Secret Key (sb_secret_...):", self.var_supa_key, "*"),
            ("Link Web Vercel cho học sinh:", self.var_web_url, ""),
        ]:
            row = ttk.Frame(f)
            row.pack(fill="x", pady=6)
            ttk.Label(row, text=label, width=32).pack(side="left")
            ttk.Entry(row, textvariable=var, width=70, show=show).pack(side="left", fill="x", expand=True)

        btns = ttk.Frame(f)
        btns.pack(anchor="w", pady=14)
        ttk.Button(btns, text="💾 Lưu & Kiểm tra kết nối", command=self._save_and_test_conn).pack(side="left", padx=(0, 10))

        ttk.Label(
            f,
            text="Hướng dẫn: Dán Secret key (sb_secret_...) từ Supabase -> Settings -> API Keys vào ô trên rồi bấm Lưu.\n"
                 "Sau khi lưu, mọi thao tác xuất đề trên App sẽ đẩy thẳng lên Web Vercel và tự đồng bộ bài làm học sinh về App!",
            foreground="#475569",
        ).pack(anchor="w", pady=6)

    def _save_and_test_conn(self):
        self.cfg = {
            "supabase_url": self.var_supa_url.get().strip(),
            "supabase_key": self.var_supa_key.get().strip(),
            "web_url": self.var_web_url.get().strip().rstrip("/") or DEFAULT_WEB_URL,
        }
        save_config(self.cfg)
        self._check_conn_async(show_msg=True)

    def _check_conn_async(self, show_msg: bool = False):
        def _run():
            try:
                c = self._client()
                if not c.is_ready():
                    self.after(0, lambda: self.lbl_conn.config(text="⚠️ Chưa nhập Secret Key", bg="#b45309"))
                    return
                c.test_connection()
                self.after(0, lambda: self.lbl_conn.config(text="🟢 Đã kết nối Supabase", bg="#15803d"))
                self.after(0, self._refresh_exam_codes)
                if show_msg:
                    self.after(0, lambda: messagebox.showinfo("Thành công", "Kết nối Supabase thành công!"))
            except Exception as e:
                self.after(0, lambda: self.lbl_conn.config(text="🔴 Lỗi kết nối", bg="#b91c1c"))
                if show_msg:
                    self.after(0, lambda: messagebox.showerror("Lỗi kết nối", str(e)))

        threading.Thread(target=_run, daemon=True).start()

    # ---------------- TAB 1: CREATE & PUBLISH ----------------
    def _build_create_tab(self):
        paned = ttk.PanedWindow(self.tab_create, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=8)

        left = ttk.Frame(paned, padding=8)
        right = ttk.Frame(paned, padding=8)
        paned.add(left, weight=1)
        paned.add(right, weight=1)

        # Left: File & Sampler
        top_btns = ttk.Frame(left)
        top_btns.pack(fill="x", pady=(0, 8))
        ttk.Button(top_btns, text="📂 Mở file .tex (ex_test)", command=self._open_tex_file).pack(side="left", padx=(0, 8))
        ttk.Button(top_btns, text="🔍 Phân tích & Biên dịch TikZ", command=self._parse_tex_async).pack(side="left")

        self.lbl_parse_status = ttk.Label(left, text="Chưa nạp file .tex nào.", foreground="#475569")
        self.lbl_parse_status.pack(anchor="w", pady=(0, 6))

        self.txt_tex = tk.Text(left, height=12, font=("Consolas", 9))
        self.txt_tex.pack(fill="both", expand=True, pady=(0, 8))

        # Config Box
        cfg_box = ttk.LabelFrame(left, text="🎯 Cấu hình đề thi (Thang 10đ • Nhiều mã đề không trùng)", padding=10)
        cfg_box.pack(fill="x")

        r1 = ttk.Frame(cfg_box)
        r1.pack(fill="x", pady=3)
        ttk.Label(r1, text="Tên đề:", width=10).pack(side="left")
        self.var_title = tk.StringVar(value="Đề kiểm tra - Thầy Vương NTK")
        ttk.Entry(r1, textvariable=self.var_title).pack(side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Label(r1, text="Mã đề:").pack(side="left")
        self.var_code = tk.StringVar(value="")
        ttk.Entry(r1, textvariable=self.var_code, width=12).pack(side="left", padx=(4, 8))
        ttk.Label(r1, text="Phút:").pack(side="left")
        self.var_duration = tk.StringVar(value="45")
        ttk.Entry(r1, textvariable=self.var_duration, width=5).pack(side="left")

        r2 = ttk.Frame(cfg_box)
        r2.pack(fill="x", pady=5)
        self.var_cnt_mcq = tk.StringVar(value="0")
        self.var_cnt_tf = tk.StringVar(value="0")
        self.var_cnt_blank = tk.StringVar(value="0")
        self.var_num_codes = tk.StringVar(value="1")
        for lbl, var in [("TN (0.25đ):", self.var_cnt_mcq), ("Đ/S (1.0đ):", self.var_cnt_tf), ("TLN (0.25đ):", self.var_cnt_blank), ("Số mã đề:", self.var_num_codes)]:
            ttk.Label(r2, text=lbl).pack(side="left")
            ttk.Entry(r2, textvariable=var, width=5).pack(side="left", padx=(2, 10))

        self.var_shuffle = tk.BooleanVar(value=True)
        self.var_show_exp = tk.BooleanVar(value=True)
        r3 = ttk.Frame(cfg_box)
        r3.pack(fill="x", pady=3)
        ttk.Checkbutton(r3, text="Trộn ngẫu nhiên", variable=self.var_shuffle).pack(side="left", padx=(0, 12))
        ttk.Checkbutton(r3, text="Hiện lời giải sau khi nộp", variable=self.var_show_exp).pack(side="left")

        r4 = ttk.Frame(cfg_box)
        r4.pack(fill="x", pady=(6, 0))
        ttk.Button(r4, text="⚖️ Chia chuẩn 10đ", command=self._auto_balance_10).pack(side="left", padx=(0, 6))
        ttk.Button(r4, text="🎲 Tạo đề & Xem trước", command=self._generate_sets).pack(side="left", padx=(0, 6))
        ttk.Button(r4, text="🚀 Xuất bản lên Web", command=self._publish_sets_async).pack(side="right")

        self.lbl_points = ttk.Label(cfg_box, text="", foreground="#312e81", font=("Segoe UI", 9, "bold"))
        self.lbl_points.pack(anchor="w", pady=(6, 0))

        # Right: Preview & Swap
        prev_top = ttk.Frame(right)
        prev_top.pack(fill="x", pady=(0, 6))
        ttk.Label(prev_top, text="👁️ Xem trước câu hỏi trong đề", font=("Segoe UI", 10, "bold")).pack(side="left")
        self.cmb_set = ttk.Combobox(prev_top, state="readonly", width=16)
        self.cmb_set.pack(side="left", padx=8)
        self.cmb_set.bind("<<ComboboxSelected>>", lambda e: self._on_select_set())
        ttk.Button(prev_top, text="🌐 Xem đẹp trên trình duyệt (KaTeX + TikZ)", command=self._preview_in_browser).pack(side="right")

        cols = ("stt", "type", "fig", "stem")
        self.tree_prev = ttk.Treeview(right, columns=cols, show="headings", selectmode="browse")
        self.tree_prev.heading("stt", text="Câu")
        self.tree_prev.heading("type", text="Dạng")
        self.tree_prev.heading("fig", text="Hình")
        self.tree_prev.heading("stem", text="Nội dung tóm tắt")
        self.tree_prev.column("stt", width=45, anchor="center")
        self.tree_prev.column("type", width=65, anchor="center")
        self.tree_prev.column("fig", width=55, anchor="center")
        self.tree_prev.column("stem", width=380)
        self.tree_prev.pack(fill="both", expand=True)

        prev_bot = ttk.Frame(right)
        prev_bot.pack(fill="x", pady=(8, 0))
        ttk.Button(prev_bot, text="🔄 Bỏ câu đang chọn & Tự động đổi câu khác", command=self._replace_selected_q).pack(side="left")
        ttk.Button(prev_bot, text="♻️ Khôi phục câu đã loại", command=self._reset_excluded).pack(side="right")

    def _open_tex_file(self):
        path = filedialog.askopenfilename(filetypes=[("LaTeX ex_test", "*.tex *.txt"), ("All files", "*.*")])
        if not path:
            return
        p = Path(path)
        self.txt_tex.delete("1.0", "end")
        self.txt_tex.insert("1.0", p.read_text(encoding="utf-8", errors="replace"))
        self.var_title.set(p.stem)
        self._parse_tex_async()

    def _parse_tex_async(self):
        tex = self.txt_tex.get("1.0", "end").strip()
        if not tex:
            messagebox.showwarning("Thiếu nội dung", "Vui lòng chọn file .tex hoặc dán mã ex_test.")
            return
        self.lbl_parse_status.config(text="⏳ Đang phân tích & biên dịch hình TikZ song song...", foreground="#1d4ed8")

        def _run():
            qs, essays = parse_ex_test_with_stats(tex)
            raw = []
            for idx, q in enumerate(qs):
                d = asdict(q)
                d["_uid"] = idx
                raw.append(d)

            def _done():
                self.all_questions = raw
                self.excluded_uids.clear()
                mcqs = sum(1 for q in raw if q["qtype"] == "MCQ")
                tfs = sum(1 for q in raw if q["qtype"] == "TF")
                blanks = sum(1 for q in raw if q["qtype"] == "BLANK")
                svgs = sum(len(q.get("figures", [])) for q in raw)
                self.lbl_parse_status.config(
                    text=f"✅ {len(raw)} câu ({mcqs} TN | {tfs} Đ/S | {blanks} TLN) • Lọc bỏ {essays} tự luận • {svgs} hình TikZ SVG",
                    foreground="#15803d",
                )
                self._auto_balance_10()

            self.after(0, _done)

        threading.Thread(target=_run, daemon=True).start()

    def _auto_balance_10(self):
        avail = [q for q in self.all_questions if q["_uid"] not in self.excluded_uids]
        max_m = sum(1 for q in avail if q["qtype"] == "MCQ")
        max_t = sum(1 for q in avail if q["qtype"] == "TF")
        max_b = sum(1 for q in avail if q["qtype"] == "BLANK")

        n_tf = min(4, max_t)
        rem_units = round((10.0 - n_tf * 1.0) / 0.25)
        if max_m + max_b < rem_units:
            n_tf = max(0, min(max_t, int((10.0 - (max_m + max_b) * 0.25) // 1.0)))
            rem_units = round((10.0 - n_tf * 1.0) / 0.25)
        n_b = min(6, max_b, rem_units)
        n_m = min(max_m, rem_units - n_b)
        if n_m + n_b < rem_units and max_b > n_b:
            n_b = min(max_b, rem_units - n_m)

        self.var_cnt_mcq.set(str(n_m))
        self.var_cnt_tf.set(str(n_t := n_tf))
        self.var_cnt_blank.set(str(n_b))
        self._generate_sets()

    def _generate_sets(self):
        n_m = int(self.var_cnt_mcq.get() or 0)
        n_t = int(self.var_cnt_tf.get() or 0)
        n_b = int(self.var_cnt_blank.get() or 0)
        n_codes = max(1, int(self.var_num_codes.get() or 1))
        shuf = self.var_shuffle.get()

        avail = [q for q in self.all_questions if q["_uid"] not in self.excluded_uids]
        pm = [q for q in avail if q["qtype"] == "MCQ"]
        pt = [q for q in avail if q["qtype"] == "TF"]
        pb = [q for q in avail if q["qtype"] == "BLANK"]
        if shuf:
            random.shuffle(pm)
            random.shuffle(pt)
            random.shuffle(pb)

        self.exam_sets = []
        for c in range(n_codes):
            chunk = pm[c * n_m : (c + 1) * n_m] + pt[c * n_t : (c + 1) * n_t] + pb[c * n_b : (c + 1) * n_b]
            if chunk:
                self.exam_sets.append(chunk)
        if not self.exam_sets:
            self.exam_sets = [[]]

        raw_pts = n_m * 0.25 + n_t * 1.0 + n_b * 0.25
        max_disjoint = min(
            len(pm) // n_m if n_m > 0 else 99,
            len(pt) // n_t if n_t > 0 else 99,
            len(pb) // n_b if n_b > 0 else 99,
        )
        if max_disjoint == 99:
            max_disjoint = 1
        self.lbl_points.config(
            text=f"Điểm gốc: {raw_pts:.2f}đ (tự quy về thang 10) | Tối đa {max_disjoint} mã đề không trùng câu"
        )

        self.cmb_set["values"] = [f"Mã đề {i + 1} ({len(s)} câu)" for i, s in enumerate(self.exam_sets)]
        self.cmb_set.current(0)
        self.active_set_idx = 0
        self._render_preview_tree()

    def _on_select_set(self):
        idx = self.cmb_set.current()
        if idx >= 0:
            self.active_set_idx = idx
            self._render_preview_tree()

    def _render_preview_tree(self):
        for item in self.tree_prev.get_children():
            self.tree_prev.delete(item)
        qs = self.exam_sets[self.active_set_idx] if self.exam_sets else []
        for i, q in enumerate(qs):
            stem_short = q["stem"].replace("\n", " ")[:95]
            fig_cnt = f"{len(q.get('figures', []))} SVG" if q.get("figures") else "-"
            self.tree_prev.insert("", "end", iid=str(i), values=(i + 1, q["qtype"], fig_cnt, stem_short))

    def _replace_selected_q(self):
        sel = self.tree_prev.selection()
        if not sel:
            messagebox.showinfo("Chọn câu", "Hãy bấm chọn 1 câu trong bảng xem trước để đổi.")
            return
        idx = int(sel[0])
        qs = self.exam_sets[self.active_set_idx]
        removed = qs[idx]
        self.excluded_uids.add(removed["_uid"])

        used = {q["_uid"] for s in self.exam_sets for q in s}
        spares = [
            q for q in self.all_questions
            if q["qtype"] == removed["qtype"] and q["_uid"] not in self.excluded_uids and q["_uid"] not in used
        ]
        if spares:
            pick = random.choice(spares) if self.var_shuffle.get() else spares[0]
            qs[idx] = pick
        else:
            qs.pop(idx)
            messagebox.showwarning("Hết câu dự phòng", f"Kho đã hết câu {removed['qtype']} dự phòng.")
        self._render_preview_tree()

    def _reset_excluded(self):
        self.excluded_uids.clear()
        self._generate_sets()

    def _preview_in_browser(self):
        qs = self.exam_sets[self.active_set_idx] if self.exam_sets else []
        if not qs:
            return
        cards = []
        for i, q in enumerate(qs, 1):
            stem = q["stem"].replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            for f_idx, fig in enumerate(q.get("figures", [])):
                stem = stem.replace(f"[[FIG_{f_idx}]]", f"<div style='margin:8px 0;'>{fig}</div>")
            opts = ""
            if q["qtype"] in ("MCQ", "TF"):
                opts = "".join(
                    f"<div style='padding:4px 8px;border:1px solid #cbd5e1;margin:4px 0;border-radius:6px;{'background:#dcfce7;font-weight:bold;' if o_i in q.get('correct_indices', []) else ''}'>{o}</div>"
                    for o_i, o in enumerate(q.get("options", []))
                )
            else:
                opts = f"<div style='color:#15803d;font-weight:bold;'>Đáp án: {q.get('short_answer', '')}</div>"
            cards.append(f"<div style='border:1px solid #cbd5e1;padding:12px;margin:10px 0;border-radius:8px;background:#fff;'><b>Câu {i} ({q['qtype']}):</b><div style='white-space:pre-wrap;margin:6px 0;'>{stem}</div>{opts}</div>")

        html_doc = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>Xem trước đề</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.css">
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/katex.min.js"></script>
<script defer src="https://cdn.jsdelivr.net/npm/katex@0.16.11/dist/contrib/auto-render.min.js" onload="renderMathInElement(document.body,{{delimiters:[{{left:'$$',right:'$$',display:true}},{{left:'$',right:'$',display:false}}],throwOnError:false}});"></script>
</head><body style="font-family:Segoe UI,sans-serif;max-width:900px;margin:20px auto;background:#f8fafc;">
<h2>Xem trước Mã đề {self.active_set_idx + 1} ({len(qs)} câu)</h2>{''.join(cards)}</body></html>"""
        tmp = Path(tempfile.gettempdir()) / "thayvuong_preview.html"
        tmp.write_text(html_doc, encoding="utf-8")
        webbrowser.open(tmp.as_uri())

    def _publish_sets_async(self):
        client = self._client()
        if not client.is_ready():
            messagebox.showwarning("Chưa cấu hình", "Vào tab '⚙️ Kết nối Supabase' nhập Secret Key trước.")
            self.nb.select(self.tab_settings)
            return
        if not self.exam_sets or not self.exam_sets[0]:
            messagebox.showwarning("Chưa có đề", "Vui lòng phân tích file .tex trước.")
            return

        base_code = self.var_code.get().strip().upper()
        if not base_code:
            base_code = "".join(random.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(5))
        base_title = self.var_title.get().strip() or "Đề kiểm tra"
        duration = max(1, int(self.var_duration.get() or 45))
        show_exp = self.var_show_exp.get()
        web_url = self.var_web_url.get().strip().rstrip("/") or DEFAULT_WEB_URL

        def _run():
            links = []
            try:
                for i, qs in enumerate(self.exam_sets):
                    if not qs:
                        continue
                    code = f"{base_code}-0{i + 1}" if len(self.exam_sets) > 1 else base_code
                    title = f"{base_title} (Mã {i + 1})" if len(self.exam_sets) > 1 else base_title
                    clean_qs = [{k: v for k, v in q.items() if k != "_uid"} for q in qs]
                    client.save_exam({
                        "code": code,
                        "title": title,
                        "duration_minutes": duration,
                        "show_explanation": show_exp,
                        "questions": clean_qs,
                    })
                    links.append(f"{code}: {web_url}/?code={code}")

                def _ok():
                    self._refresh_exam_codes()
                    msg = "Đã xuất bản thành công lên Web!\n\nLink gửi học sinh:\n" + "\n".join(links)
                    self.clipboard_clear()
                    self.clipboard_append("\n".join(links))
                    messagebox.showinfo("Xuất bản thành công (đã copy link)", msg)

                self.after(0, _ok)
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Lỗi xuất bản", str(e)))

        threading.Thread(target=_run, daemon=True).start()

    # ---------------- TAB 2: LIVE MONITOR ----------------
    def _build_monitor_tab(self):
        top = ttk.Frame(self.tab_monitor, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Chọn mã đề:").pack(side="left")
        self.cmb_mon_code = ttk.Combobox(top, state="readonly", width=18)
        self.cmb_mon_code.pack(side="left", padx=8)
        ttk.Button(top, text="🔄 Làm mới DS đề", command=self._refresh_exam_codes).pack(side="left", padx=(0, 8))
        self.btn_mon_toggle = ttk.Button(top, text="▶️ Bắt đầu theo dõi (3s/lần)", command=self._toggle_monitor)
        self.btn_mon_toggle.pack(side="left")
        self.lbl_mon_sum = ttk.Label(top, text="", font=("Segoe UI", 9, "bold"), foreground="#312e81")
        self.lbl_mon_sum.pack(side="right")

        cols = ("sid", "name", "cls", "prog", "status", "alert", "score")
        self.tree_mon = ttk.Treeview(self.tab_monitor, columns=cols, show="headings")
        for cid, txt, w in [
            ("sid", "Mã HS", 100),
            ("name", "Họ và tên", 200),
            ("cls", "Lớp", 80),
            ("prog", "Tiến độ", 90),
            ("status", "Trạng thái", 110),
            ("alert", "Giám sát / Cảnh báo", 260),
            ("score", "Điểm / 10", 90),
        ]:
            self.tree_mon.heading(cid, text=txt)
            self.tree_mon.column(cid, width=w)
        self.tree_mon.tag_configure("warn", background="#fee2e2", foreground="#991b1b")
        self.tree_mon.tag_configure("done", background="#dcfce7", foreground="#166534")
        self.tree_mon.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _toggle_monitor(self):
        if self.monitor_running:
            self.monitor_running = False
            self.btn_mon_toggle.config(text="▶️ Bắt đầu theo dõi (3s/lần)")
        else:
            if not self.cmb_mon_code.get():
                messagebox.showinfo("Chọn đề", "Vui lòng chọn mã đề cần theo dõi.")
                return
            self.monitor_running = True
            self.btn_mon_toggle.config(text="⏸️ Dừng theo dõi")
            self._poll_monitor()

    def _poll_monitor(self):
        if not self.monitor_running:
            return
        code = self.cmb_mon_code.get()

        def _run():
            try:
                sessions = self._client().list_sessions(code)

                def _upd():
                    for item in self.tree_mon.get_children():
                        self.tree_mon.delete(item)
                    doing = sum(1 for s in sessions if s.get("status") == "doing")
                    done = sum(1 for s in sessions if s.get("status") == "submitted")
                    self.lbl_mon_sum.config(text=f"Đang làm: {doing} | Đã nộp: {done}")
                    for s in sessions:
                        v = s.get("violation_count", 0) or 0
                        idle = s.get("idle_seconds", 0) or 0
                        st = s.get("status", "doing")
                        alerts = []
                        if v > 0:
                            alerts.append(f"🚨 Rời tab: {v} lần")
                        if st == "doing" and idle >= 30:
                            alerts.append(f"⚠️ Ngưng thao tác {idle}s")
                        tag = "warn" if alerts else ("done" if st == "submitted" else "")
                        sc = f"{s.get('score')}/{s.get('max_score')}" if s.get("score") is not None else "-"
                        self.tree_mon.insert(
                            "",
                            "end",
                            values=(
                                s.get("student_id", ""),
                                s.get("student_name", ""),
                                s.get("student_class", ""),
                                f"{s.get('answered_count', 0)}/{s.get('total_questions', 0)}",
                                "✅ Đã nộp" if st == "submitted" else "🟢 Đang làm",
                                " | ".join(alerts) if alerts else "Bình thường",
                                sc,
                            ),
                            tags=(tag,),
                        )

                self.after(0, _upd)
            except Exception:
                pass
            if self.monitor_running:
                self.after(3000, self._poll_monitor)

        threading.Thread(target=_run, daemon=True).start()

    # ---------------- TAB 3: SCORES & EXCEL ----------------
    def _build_scores_tab(self):
        top = ttk.Frame(self.tab_scores, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Chọn mã đề:").pack(side="left")
        self.cmb_score_code = ttk.Combobox(top, state="readonly", width=18)
        self.cmb_score_code.pack(side="left", padx=8)
        ttk.Button(top, text="📥 Tải bảng điểm", command=self._load_scores_async).pack(side="left", padx=(0, 8))
        ttk.Button(top, text="📊 Xuất Excel (.xlsx)", command=self._export_excel).pack(side="left")
        ttk.Button(top, text="🗑️ Xóa đề đang chọn", command=self._delete_selected_exam).pack(side="right")

        cols = ("sid", "name", "cls", "p1", "p2", "p3", "total")
        self.tree_scores = ttk.Treeview(self.tab_scores, columns=cols, show="headings")
        for cid, txt, w in [
            ("sid", "Mã HS", 110),
            ("name", "Họ và tên", 220),
            ("cls", "Lớp", 90),
            ("p1", "Phần I", 90),
            ("p2", "Phần II", 90),
            ("p3", "Phần III", 90),
            ("total", "Tổng điểm / 10", 120),
        ]:
            self.tree_scores.heading(cid, text=txt)
            self.tree_scores.column(cid, width=w)
        self.tree_scores.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _refresh_exam_codes(self):
        def _run():
            try:
                exams = self._client().list_exams()
                codes = [e["code"] for e in exams]

                def _upd():
                    self.cmb_mon_code["values"] = codes
                    self.cmb_score_code["values"] = codes
                    if codes:
                        if not self.cmb_mon_code.get():
                            self.cmb_mon_code.current(0)
                        if not self.cmb_score_code.get():
                            self.cmb_score_code.current(0)

                self.after(0, _upd)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _load_scores_async(self):
        code = self.cmb_score_code.get()
        if not code:
            return

        def _run():
            try:
                subs = self._client().list_submissions(code)

                def _upd():
                    self.current_subs = subs
                    for item in self.tree_scores.get_children():
                        self.tree_scores.delete(item)
                    for s in subs:
                        self.tree_scores.insert(
                            "",
                            "end",
                            values=(
                                s.get("student_id", ""),
                                s.get("student_name", ""),
                                s.get("student_class", ""),
                                s.get("part1_score", 0),
                                s.get("part2_score", 0),
                                s.get("part3_score", 0),
                                f"{s.get('score', 0)}/{s.get('max_score', 10)}",
                            ),
                        )

                self.after(0, _upd)
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Lỗi tải điểm", str(e)))

        threading.Thread(target=_run, daemon=True).start()

    def _export_excel(self):
        if not self.current_subs:
            messagebox.showinfo("Trống", "Chưa có dữ liệu điểm để xuất.")
            return
        code = self.cmb_score_code.get() or "bang_diem"
        save_path = filedialog.asksaveasfilename(
            defaultextension=".xlsx",
            initialfile=f"Bang_diem_{code}.xlsx",
            filetypes=[("Excel Workbook", "*.xlsx")],
        )
        if not save_path:
            return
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
        for s in self.current_subs:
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
        wb.save(save_path)
        messagebox.showinfo("Xuất Excel thành công", f"Đã lưu bảng điểm tại:\n{save_path}")

    def _delete_selected_exam(self):
        code = self.cmb_score_code.get()
        if not code:
            return
        if not messagebox.askyesno("Xác nhận", f"Xóa đề {code} và toàn bộ bài làm của đề này trên Supabase?"):
            return
        try:
            self._client().delete_exam(code)
            self._refresh_exam_codes()
            messagebox.showinfo("Đã xóa", f"Đã xóa đề {code}.")
        except Exception as e:
            messagebox.showerror("Lỗi xóa", str(e))


if __name__ == "__main__":
    app = TeacherApp()
    app.mainloop()
