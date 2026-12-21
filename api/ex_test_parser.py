"""
Parser for Vietnamese LaTeX `ex_test` format.
Supports:
- \\begin{ex} ... \\end{ex}
- \\choice (MCQ 4 options with \\True)
- \\choiceTF / \\choiceTFt (True/False 4 statements with \\True)
- \\shortans (Short answer / Fill-in-the-blank)
- \\loigiai{...} (Solution/Explanation)
- \\immini{...}{...} (Text + figure wrapper)
"""

from __future__ import annotations

import base64
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

try:
    from tikz_renderer import compile_tikz_to_html, extract_tikz_preamble
except ImportError:
    from api.tikz_renderer import compile_tikz_to_html, extract_tikz_preamble


@dataclass
class ParsedQuestion:
    index: int
    qtype: str  # "MCQ", "TF", "BLANK"
    stem: str
    options: List[str] = field(default_factory=list)
    correct_indices: List[int] = field(default_factory=list)
    short_answer: str = ""
    explanation: str = ""
    figures: List[str] = field(default_factory=list)
    explanation_figures: List[str] = field(default_factory=list)
    has_figure: bool = False
    warnings: List[str] = field(default_factory=list)
    raw: str = ""


def strip_latex_comments(text: str) -> str:
    """Remove unescaped % comments from LaTeX source."""
    lines = text.splitlines()
    cleaned = []
    for line in lines:
        out = []
        i = 0
        n = len(line)
        while i < n:
            if line[i] == "\\" and i + 1 < n and line[i + 1] == "%":
                out.append("\\%")
                i += 2
                continue
            if line[i] == "%":
                break
            out.append(line[i])
            i += 1
        cleaned.append("".join(out))
    return "\n".join(cleaned)


def read_braced_group(text: str, pos: int) -> Tuple[Optional[str], int]:
    """Read a {...} group starting at or after pos (skipping whitespace).
    Returns (inner_content, next_pos). Returns (None, pos) if not found.
    """
    n = len(text)
    i = pos
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] != "{":
        return None, pos

    depth = 0
    start = i + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("{", "}", "\\"):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return None, pos


def read_optional_bracket(text: str, pos: int) -> Tuple[Optional[str], int]:
    """Read an optional [...] group starting at or after pos."""
    n = len(text)
    i = pos
    while i < n and text[i].isspace():
        i += 1
    if i >= n or text[i] != "[":
        return None, pos

    depth = 0
    start = i + 1
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("[", "]", "\\"):
            i += 2
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return None, pos


def _convert_system_macro(text: str, macro: str, left_delim: str) -> str:
    """Convert \\hoac{...} or \\heva{...} to KaTeX-compatible array."""
    pattern = re.compile(r"\\" + macro + r"(?![a-zA-Z])")
    while True:
        m = pattern.search(text)
        if not m:
            break
        inner, end_pos = read_braced_group(text, m.end())
        if inner is None:
            break
        replacement = rf"\left{left_delim}\begin{{array}}{{l}} {inner.strip()} \end{{array}}\right."
        text = text[: m.start()] + replacement + text[end_pos:]
    return text


def _replace_macro_with_arg(text: str, macro: str, fmt: str) -> str:
    """Replace \\macro{arg} with fmt.format(arg) outside/inside text."""
    pattern = re.compile(r"\\" + macro + r"(?![a-zA-Z])")
    out = []
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        inner, end_pos = read_braced_group(text, m.end())
        if inner is None:
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        out.append(text[pos : m.start()])
        out.append(fmt.format(inner.strip()))
        pos = end_pos
    return "".join(out)


def _convert_list_env(text: str, env_name: str, mode: str) -> str:
    """Convert \\begin{enumerate|itemize|listEX}...\\end{...} into clean readable lines."""
    pattern = re.compile(
        r"\\begin\{" + env_name + r"\}(?:\[[^\]]*\])?(.*?)\\end\{" + env_name + r"\}",
        re.DOTALL,
    )

    def _repl(m: re.Match) -> str:
        body = m.group(1)
        # Split on \item (with optional [custom_label])
        parts = re.split(r"\\item(?![a-zA-Z])", body)
        lines: List[str] = []
        idx = 0
        for part in parts[1:]:
            p = part.lstrip()
            custom_lbl = None
            if p.startswith("["):
                lbl, next_p = read_optional_bracket(p, 0)
                if lbl is not None:
                    custom_lbl = lbl.strip()
                    p = p[next_p:].lstrip()
            idx += 1
            if custom_lbl is not None:
                prefix = f"{custom_lbl} " if custom_lbl else ""
            elif mode == "number":
                prefix = f"{idx}. "
            elif mode == "alpha":
                letter = chr(96 + idx) if idx <= 26 else str(idx)
                prefix = f"{letter}) "
            else:
                prefix = "• "
            p_clean = re.sub(r"\s*\n\s*", " ", p).strip()
            lines.append(f"{prefix}{p_clean}")
        return "\n" + "\n".join(lines) + "\n"

    return pattern.sub(_repl, text)


def clean_latex_text(text: str) -> str:
    """Clean ex_test-specific macros while preserving $...$ / $$...$$ math for KaTeX."""
    if not text:
        return ""

    # Convert list environments (enumerate, itemize, listEX)
    text = _convert_list_env(text, "enumerate", "number")
    text = _convert_list_env(text, "itemize", "bullet")
    text = _convert_list_env(text, "listEX", "alpha")

    # Remove layout hints from ex_test
    for macro in ("haicot", "motcot", "boncot", "allowbreak", "noindent", "centering"):
        text = re.sub(r"\\" + macro + r"(?![a-zA-Z])\s*", "", text)

    # Quotes
    text = text.replace("\\lq ", "'").replace("\\lq", "'")
    text = text.replace("\\rq ", "'").replace("\\rq", "'")

    # Convert \hoac and \heva to KaTeX array
    text = _convert_system_macro(text, "hoac", "[")
    text = _convert_system_macro(text, "heva", "{")

    # Convert common Vietnamese math aliases if present
    text = re.sub(r"\\vec\s*\{", r"\\overrightarrow{", text)
    text = re.sub(r"\\R(?![a-zA-Z])", r"\\mathbb{R}", text)
    text = re.sub(r"\\N(?![a-zA-Z])", r"\\mathbb{N}", text)
    text = re.sub(r"\\Z(?![a-zA-Z])", r"\\mathbb{Z}", text)
    text = re.sub(r"\\Q(?![a-zA-Z])", r"\\mathbb{Q}", text)

    # Convert text formatting macros (keep simple plain/markdown-friendly or clean text)
    text = _replace_macro_with_arg(text, "textbf", "{}")
    text = _replace_macro_with_arg(text, "textit", "{}")
    text = _replace_macro_with_arg(text, "emph", "{}")
    text = _replace_macro_with_arg(text, "underline", "{}")

    # Remove center environment wrappers
    text = re.sub(r"\\(?:begin|end)\{center\}\s*", "\n", text)

    # Normalize \[...\] and \(...\) to $$...$$ and $...$
    text = text.replace("\\[", "$$").replace("\\]", "$$")
    text = text.replace("\\(", "$").replace("\\)", "$")

    # Clean whitespace
    text = text.replace("~", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _unwrap_immini(text: str) -> Tuple[str, bool]:
    """Unwrap \\immini[...]{content}{figure} -> (content + figure, has_figure)."""
    has_fig = False
    pattern = re.compile(r"\\immini(?![a-zA-Z])")
    while True:
        m = pattern.search(text)
        if not m:
            break
        _, pos = read_optional_bracket(text, m.end())
        first, pos2 = read_braced_group(text, pos)
        if first is None:
            break
        second, pos3 = read_braced_group(text, pos2)
        if second is None:
            break
        combined = first
        if second.strip():
            has_fig = True
            combined = first.rstrip() + "\n" + second.strip()
        text = text[: m.start()] + combined + text[pos3:]
    return text, has_fig


def _extract_loigiai(text: str) -> Tuple[str, str]:
    """Extract raw \\loigiai{...} from question body. Returns (body_without_loigiai, raw_explanation)."""
    m = re.search(r"\\loigiai(?![a-zA-Z])", text)
    if not m:
        return text, ""
    inner, end_pos = read_braced_group(text, m.end())
    if inner is None:
        return text, ""
    body = (text[: m.start()] + text[end_pos:]).strip()
    return body, inner


def _strip_true_marker(opt: str) -> Tuple[str, bool]:
    """Check if option has \\True and remove it."""
    m = re.search(r"\\True(?![a-zA-Z])\s*", opt)
    if not m:
        return opt, False
    cleaned = opt[: m.start()] + opt[m.end() :]
    return cleaned.strip(), True


def _split_latex_respecting_math(text: str, sep: str) -> List[str]:
    """Split text by sep (e.g. '\\\\' or '&') outside $...$, $$...$$, and {...}."""
    parts: List[str] = []
    buf: List[str] = []
    i = 0
    n = len(text)
    in_math = False
    math_delim = ""
    brace_depth = 0
    sep_len = len(sep)

    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n and text[i + 1] in ("$", "&", "%", "{", "}"):
            buf.append(text[i : i + 2])
            i += 2
            continue
        if not in_math:
            if text[i : i + 2] == "$$":
                in_math = True
                math_delim = "$$"
                buf.append("$$")
                i += 2
                continue
            if ch == "$":
                in_math = True
                math_delim = "$"
                buf.append("$")
                i += 1
                continue
            if ch == "{":
                brace_depth += 1
            elif ch == "}" and brace_depth > 0:
                brace_depth -= 1
            if brace_depth == 0 and text[i : i + sep_len] == sep:
                parts.append("".join(buf))
                buf = []
                i += sep_len
                continue
        else:
            if math_delim == "$$" and text[i : i + 2] == "$$":
                in_math = False
                buf.append("$$")
                i += 2
                continue
            if math_delim == "$" and ch == "$":
                in_math = False
                buf.append("$")
                i += 1
                continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _resolve_includegraphics(
    text: str,
    figures: List[str],
    warnings: List[str],
    base_dir: Optional[str],
    marker_prefix: str = "FIG",
) -> str:
    """Resolve \\includegraphics[...]{path} into base64 <img> inside figures[] if file exists."""
    pat = re.compile(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]*)\}")
    mime_map = {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
    }

    def _repl(m: re.Match) -> str:
        rel_path = m.group(1).strip()
        if base_dir and rel_path:
            base = Path(base_dir)
            candidates = [base / rel_path]
            if not Path(rel_path).suffix:
                for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
                    candidates.append(base / (rel_path + ext))
            for cand in candidates:
                if cand.is_file():
                    ext = cand.suffix.lower()
                    mime = mime_map.get(ext, "image/png")
                    if ext == ".svg":
                        svg_txt = cand.read_text(encoding="utf-8", errors="ignore")
                        svg_txt = re.sub(r"<\?xml[^>]*\?>\s*", "", svg_txt).strip()
                        fig_html = svg_txt
                    else:
                        b64 = base64.b64encode(cand.read_bytes()).decode("ascii")
                        fig_html = f'<img src="data:{mime};base64,{b64}" alt="{cand.name}" style="max-width:100%;height:auto;border-radius:6px;" />'
                    fig_idx = len(figures)
                    figures.append(fig_html)
                    return f"\n[[{marker_prefix}_{fig_idx}]]\n"
        warnings.append(f"Không tìm thấy ảnh \\includegraphics{{{rel_path}}} — cần chèn thủ công.")
        return " [Hình ảnh] "

    return pat.sub(_repl, text)


def _process_visuals(
    text: str,
    figures: List[str],
    warnings: List[str],
    extra_preamble: str,
    base_dir: Optional[str],
    marker_prefix: str = "FIG",
) -> str:
    """Compile TikZ, resolve \\includegraphics, and convert tabular/longtable in text."""
    tikz_pattern = re.compile(r"\\begin\{tikzpicture\}.*?\\end\{tikzpicture\}", re.DOTALL)
    tikz_matches = list(tikz_pattern.finditer(text))

    if tikz_matches:
        codes = [m.group(0) for m in tikz_matches]
        if len(codes) == 1:
            rendered_list = [compile_tikz_to_html(codes[0], extra_preamble=extra_preamble)]
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                rendered_list = list(
                    pool.map(lambda c: compile_tikz_to_html(c, extra_preamble=extra_preamble), codes)
                )

        parts: List[str] = []
        last_end = 0
        for m, rendered in zip(tikz_matches, rendered_list):
            parts.append(text[last_end : m.start()])
            if rendered:
                fig_idx = len(figures)
                figures.append(rendered)
                parts.append(f"\n[[{marker_prefix}_{fig_idx}]]\n")
            else:
                warnings.append("Không biên dịch được hình TikZ (cần LaTeX/dvisvgm trên máy tạo đề).")
                parts.append(" [Hình vẽ TikZ] ")
            last_end = m.end()
        parts.append(text[last_end:])
        text = "".join(parts)

    if re.search(r"\\includegraphics", text):
        text = _resolve_includegraphics(text, figures, warnings, base_dir, marker_prefix=marker_prefix)

    text = _convert_tables_to_figures(text, figures, marker_prefix=marker_prefix)
    return text


def _convert_tables_to_figures(block: str, figures: List[str], marker_prefix: str = "FIG") -> str:
    """Convert \\begin{tabular}{...}...\\end{tabular} and \\begin{longtable}{...}...\\end{longtable}
    into HTML <table> elements stored in figures[] with [[FIG_i]] markers.
    """
    import html as _html

    table_pat = re.compile(r"\\begin\{(tabular|longtable)\}")
    while True:
        m = table_pat.search(block)
        if not m:
            break
        env = m.group(1)
        end_tag = rf"\end{{{env}}}"
        end_idx = block.find(end_tag, m.end())
        if end_idx == -1:
            break

        pos = m.end()
        # Skip optional [...] and {colspec}
        _, pos = read_optional_bracket(block, pos)
        _, pos = read_braced_group(block, pos)
        body = block[pos:end_idx]

        # Clean table-only commands
        body = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead|endfoot|endlastfoot)(?![a-zA-Z])", "", body)
        body = re.sub(r"\\cline\{[^}]*\}", "", body)

        raw_rows = _split_latex_respecting_math(body, r"\\")
        html_rows: List[str] = []
        for r_idx, raw_row in enumerate(raw_rows):
            row_str = raw_row.strip()
            if not row_str:
                continue
            cells = _split_latex_respecting_math(row_str, "&")
            td_tag = "th" if r_idx == 0 and "\\hline" in block[m.start():end_idx] else "td"
            tds: List[str] = []
            for cell in cells:
                c_clean = clean_latex_text(cell)
                c_html = _html.escape(c_clean).replace("\n", "<br>")
                # Resolve any [[FIG_k]] inside table cell directly
                for f_k, fig_html in enumerate(figures):
                    mk = f"[[FIG_{f_k}]]"
                    if mk in c_html:
                        c_html = c_html.replace(mk, fig_html)
                bg = "background:#f8fafc;font-weight:700;" if td_tag == "th" else ""
                tds.append(f'<{td_tag} style="border:1px solid #cbd5e1;padding:6px 10px;text-align:center;{bg}">{c_html}</{td_tag}>')
            html_rows.append("<tr>" + "".join(tds) + "</tr>")

        if html_rows:
            tbl_html = '<table class="latex-table" style="border-collapse:collapse;width:100%;font-size:13.5px;margin:4px 0;">' + "".join(html_rows) + "</table>"
            fig_idx = len(figures)
            figures.append(tbl_html)
            replacement = f"\n[[{marker_prefix}_{fig_idx}]]\n"
        else:
            replacement = ""
        block = block[: m.start()] + replacement + block[end_idx + len(end_tag) :]

    return block


def parse_single_ex_block(
    block: str, index: int, extra_preamble: str = "", base_dir: Optional[str] = None
) -> Optional[ParsedQuestion]:
    """Parse the inside of a \\begin{ex}...\\end{ex} block.
    Returns None if the block is an essay (tự luận) question without \\choice/\\choiceTF/\\shortans.
    """
    raw = block
    warnings: List[str] = []

    # Strip optional [source] at very beginning
    opt_src, after_src = read_optional_bracket(block, 0)
    if opt_src is not None:
        block = block[after_src:]

    # Extract raw \loigiai{...}
    block, raw_explanation = _extract_loigiai(block)

    # Filter out essay (tự luận) questions before compiling TikZ
    m_tf = re.search(r"\\choiceTFt?(?![a-zA-Z])", block)
    m_choice = re.search(r"\\choice(?![a-zA-Z])", block)
    m_short = re.search(r"\\shortans(?![a-zA-Z])", block)
    if not (m_tf or m_choice or m_short):
        return None

    # Unwrap \immini{text}{fig} so tikzpicture stays in block for compilation
    has_figure = bool(
        re.search(r"\\begin\{tikzpicture\}|\\includegraphics", block)
    )
    block, immini_fig = _unwrap_immini(block)
    has_figure = has_figure or immini_fig

    figures: List[str] = []
    block = _process_visuals(block, figures, warnings, extra_preamble, base_dir, marker_prefix="FIG")

    explanation_figures: List[str] = []
    explanation = ""
    if raw_explanation:
        exp_unwrapped, _ = _unwrap_immini(raw_explanation)
        exp_processed = _process_visuals(
            exp_unwrapped, explanation_figures, warnings, extra_preamble, base_dir, marker_prefix="EXP_FIG"
        )
        explanation = clean_latex_text(exp_processed)

    # Re-locate choice macros after TikZ/table replacement
    m_tf = re.search(r"\\choiceTFt?(?![a-zA-Z])", block)
    m_choice = re.search(r"\\choice(?![a-zA-Z])", block)
    m_short = re.search(r"\\shortans(?![a-zA-Z])", block)

    if m_tf:
        stem = clean_latex_text(block[: m_tf.start()])
        pos = m_tf.end()
        _, pos = read_optional_bracket(block, pos)
        options: List[str] = []
        correct_indices: List[int] = []
        for idx in range(10):
            grp, next_pos = read_braced_group(block, pos)
            if grp is None:
                break
            pos = next_pos
            opt_text, is_true = _strip_true_marker(grp)
            options.append(clean_latex_text(opt_text))
            if is_true:
                correct_indices.append(idx)
        if not options:
            warnings.append("Không đọc được các mệnh đề của \\choiceTF.")
        return ParsedQuestion(
            index=index,
            qtype="TF",
            stem=stem,
            options=options,
            correct_indices=correct_indices,
            explanation=explanation,
            figures=figures,
            explanation_figures=explanation_figures,
            has_figure=has_figure,
            warnings=warnings,
            raw=raw,
        )

    if m_choice:
        stem = clean_latex_text(block[: m_choice.start()])
        pos = m_choice.end()
        _, pos = read_optional_bracket(block, pos)
        options = []
        correct_indices = []
        for idx in range(10):
            grp, next_pos = read_braced_group(block, pos)
            if grp is None:
                break
            pos = next_pos
            opt_text, is_true = _strip_true_marker(grp)
            options.append(clean_latex_text(opt_text))
            if is_true:
                correct_indices.append(idx)
        if not correct_indices:
            warnings.append("Chưa đánh dấu đáp án đúng (\\True) trong \\choice.")
        if len(options) < 2:
            warnings.append("Số lượng phương án ít hơn 2.")
        return ParsedQuestion(
            index=index,
            qtype="MCQ",
            stem=stem,
            options=options,
            correct_indices=correct_indices,
            explanation=explanation,
            figures=figures,
            explanation_figures=explanation_figures,
            has_figure=has_figure,
            warnings=warnings,
            raw=raw,
        )

    if m_short:
        stem = clean_latex_text(block[: m_short.start()])
        pos = m_short.end()
        _, pos = read_optional_bracket(block, pos)
        ans_grp, _ = read_braced_group(block, pos)
        ans = (ans_grp or "").strip()
        # Clean LaTeX wrappers like $1,5$ or {,} in shortans
        ans = ans.replace("{,}", ",").replace("{.}", ".")
        if ans.startswith("$") and ans.endswith("$") and len(ans) >= 2:
            ans = ans[1:-1].strip()
        if not ans:
            warnings.append("Không tìm thấy đáp án trong \\shortans{...}.")
        return ParsedQuestion(
            index=index,
            qtype="BLANK",
            stem=stem,
            short_answer=ans,
            explanation=explanation,
            figures=figures,
            explanation_figures=explanation_figures,
            has_figure=has_figure,
            warnings=warnings,
            raw=raw,
        )

    return None


def parse_ex_test_with_stats(
    tex_content: str, base_dir: Optional[str] = None
) -> Tuple[List[ParsedQuestion], int]:
    """Parse all non-essay \\begin{ex}...\\end{ex} blocks (with parallel TikZ compilation).
    Returns (questions, filtered_essay_count).
    """
    extra_preamble = extract_tikz_preamble(tex_content)
    cleaned = strip_latex_comments(tex_content)
    pattern = re.compile(r"\\begin\{ex\}(.*?)\\end\{ex\}", re.DOTALL)
    blocks = [m.group(1) for m in pattern.finditer(cleaned)]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda args: parse_single_ex_block(
                    args[1], args[0] + 1, extra_preamble=extra_preamble, base_dir=base_dir
                ),
                enumerate(blocks),
            )
        )

    questions: List[ParsedQuestion] = []
    filtered_essays = 0
    for q in results:
        if q is None:
            filtered_essays += 1
        else:
            q.index = len(questions) + 1
            questions.append(q)
    return questions, filtered_essays


def parse_ex_test(tex_content: str) -> List[ParsedQuestion]:
    """Parse all non-essay \\begin{ex}...\\end{ex} blocks from a LaTeX string."""
    questions, _ = parse_ex_test_with_stats(tex_content)
    return questions
