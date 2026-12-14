"""
Compiles LaTeX tikzpicture blocks into inline SVG (via latex + dvisvgm)
with fallback to PNG data-URI (via pdflatex + pdftoppm).
"""

from __future__ import annotations

import base64
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Optional

_SVG_CACHE: Dict[str, str] = {}

HAS_LATEX = shutil.which("latex") is not None
HAS_DVISVGM = shutil.which("dvisvgm") is not None
HAS_PDFLATEX = shutil.which("pdflatex") is not None
HAS_PDFTOPPM = shutil.which("pdftoppm") is not None


def extract_tikz_preamble(tex_source: str) -> str:
    """Extract \\usetikzlibrary and \\pgfplotsset lines from full LaTeX preamble."""
    lines = []
    for m in re.finditer(r"\\usetikzlibrary\{[^}]+\}", tex_source):
        lines.append(m.group(0))
    for m in re.finditer(r"\\pgfplotsset\{[^}]+\}", tex_source):
        lines.append(m.group(0))
    return "\n".join(lines)


def compile_tikz_to_html(tikz_code: str, extra_preamble: str = "") -> Optional[str]:
    """Compile a \\begin{tikzpicture}...\\end{tikzpicture} block into <svg>...</svg> or <img>.
    Returns None if TeX tools are unavailable or compilation fails.
    """
    if not (HAS_LATEX and HAS_DVISVGM) and not (HAS_PDFLATEX and HAS_PDFTOPPM):
        return None

    key = hashlib.sha256((extra_preamble + "\n" + tikz_code).encode("utf-8")).hexdigest()
    if key in _SVG_CACHE:
        return _SVG_CACHE[key]

    tex_doc = rf"""\documentclass[tikz,border=3pt]{{standalone}}
\usepackage[utf8]{{vietnam}}
\usepackage{{amsmath,amssymb}}
\usepackage{{tkz-tab}}
\usepackage{{tkz-euclide}}
\usepackage{{pgfplots}}
\pgfplotsset{{compat=1.18}}
{extra_preamble}
\begin{{document}}
{tikz_code}
\end{{document}}
"""

    with tempfile.TemporaryDirectory(prefix="tikz_") as tmpdir:
        tmp = Path(tmpdir)
        tex_file = tmp / "fig.tex"
        tex_file.write_text(tex_doc, encoding="utf-8")

        # 1. Primary: latex -> dvi -> dvisvgm --no-fonts (crisp vector SVG, no Ghostscript needed)
        if HAS_LATEX and HAS_DVISVGM:
            try:
                subprocess.run(
                    ["latex", "-interaction=nonstopmode", "-halt-on-error", f"-output-directory={tmp}", str(tex_file)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
                dvi_file = tmp / "fig.dvi"
                if dvi_file.exists():
                    svg_file = tmp / "fig.svg"
                    subprocess.run(
                        ["dvisvgm", "--no-fonts", str(dvi_file), "-o", str(svg_file)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        check=False,
                    )
                    if svg_file.exists():
                        svg_text = svg_file.read_text(encoding="utf-8", errors="ignore")
                        # Strip XML declaration so it embeds cleanly in HTML
                        svg_text = re.sub(r"<\?xml[^>]*\?>\s*", "", svg_text).strip()
                        if "<svg" in svg_text:
                            _SVG_CACHE[key] = svg_text
                            return svg_text
            except Exception:
                pass

        # 2. Fallback: pdflatex -> pdftoppm -png
        if HAS_PDFLATEX and HAS_PDFTOPPM:
            try:
                subprocess.run(
                    ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", f"-output-directory={tmp}", str(tex_file)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
                pdf_file = tmp / "fig.pdf"
                if pdf_file.exists():
                    out_prefix = tmp / "fig_out"
                    subprocess.run(
                        ["pdftoppm", "-png", "-r", "160", "-singlefile", str(pdf_file), str(out_prefix)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        check=False,
                    )
                    png_file = tmp / "fig_out.png"
                    if png_file.exists():
                        b64 = base64.b64encode(png_file.read_bytes()).decode("ascii")
                        html = f'<img src="data:image/png;base64,{b64}" alt="TikZ Figure" style="max-width:100%;height:auto;" />'
                        _SVG_CACHE[key] = html
                        return html
            except Exception:
                pass

    return None
