# -*- coding: utf-8 -*-
"""Рендеринг сложных LaTeX-формул и Markdown-таблиц в PNG для отправки в Telegram."""

from __future__ import annotations

import io
import re
import textwrap

import matplotlib
matplotlib.use("Agg")
from matplotlib.figure import Figure


_COMPLEX_MATH_RE = re.compile(
    r"\\(?:frac|dfrac|tfrac|sqrt|sum|int|prod|lim|left|right|overline|underline|begin|cdot|times)\b"
    r"|\^\{[^}]+\}|_\{[^}]+\}"
)


def is_complex_latex(expr: str) -> bool:
    """Определяет, нужно ли рендерить формулу в PNG (иначе достаточно Unicode в тексте)."""
    return bool(_COMPLEX_MATH_RE.search(expr))


def _prepare_mathtext(expr: str) -> str:
    """Нормализация LaTeX перед mathtext matplotlib."""
    s = expr.strip()
    s = re.sub(r"\\text\{([^{}]*)\}", r"\\mathrm{\1}", s)
    s = s.replace(r"\dfrac", r"\frac").replace(r"\tfrac", r"\frac")
    s = s.replace(r"\le", r"\leq").replace(r"\ge", r"\geq")
    return s


def render_latex_to_png(latex_expr: str, dpi: int = 220) -> bytes | None:
    """Рендерит LaTeX-выражение в PNG (в памяти) через matplotlib mathtext."""
    expr = _prepare_mathtext(latex_expr)
    if not expr:
        return None
    try:
        fig = Figure(figsize=(0.1, 0.1), dpi=dpi)
        fig.patch.set_facecolor("white")
        fig.text(
            0.05,
            0.5,
            f"${expr}$",
            fontsize=15,
            color="#111827",
            va="center",
            ha="left",
        )
        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.18, facecolor="white")
        return buf.getvalue()
    except Exception:
        return None


def _parse_markdown_table(block_lines: list[str]) -> list[list[str]] | None:
    """Разбор блока строк GitHub-flavored markdown-таблицы; None если не таблица."""
    if len(block_lines) < 2:
        return None
    sep = block_lines[1].strip()
    if not re.match(r"^\|?[\s:\-]+\|[\s:\-\|]*$", sep):
        return None

    rows: list[list[str]] = []
    for idx, line in enumerate(block_lines):
        if idx == 1:
            continue
        stripped = line.strip().strip("|")
        cells = [c.strip() for c in stripped.split("|")]
        rows.append(cells)

    if not rows:
        return None
    ncols = max(len(r) for r in rows)
    for r in rows:
        while len(r) < ncols:
            r.append("")
    return rows


def render_table_to_png(rows: list[list[str]], dpi: int = 200) -> bytes | None:
    """Рендерит таблицу в PNG-изображение с переносом текста и шапкой."""
    if not rows or not rows[0]:
        return None
    try:
        ncols = len(rows[0])
        nrows = len(rows)
        wrap_width = max(14, min(32, 72 // max(1, ncols)))

        wrapped_rows: list[list[str]] = []
        max_lines_per_row: list[int] = []
        for r in rows:
            wr = [textwrap.fill(c or " ", width=wrap_width) for c in r]
            wrapped_rows.append(wr)
            max_lines_per_row.append(max(w.count("\n") + 1 for w in wr))

        fig_w = max(5.5, min(12.5, ncols * 2.2))
        total_lines = sum(max_lines_per_row)
        fig_h = max(1.6, min(14.0, total_lines * 0.34 + 0.6))

        fig = Figure(figsize=(fig_w, fig_h), dpi=dpi)
        fig.patch.set_facecolor("white")
        ax = fig.add_axes([0.02, 0.02, 0.96, 0.96])
        ax.axis("off")

        table = ax.table(
            cellText=wrapped_rows[1:] if nrows > 1 else [[""] * ncols],
            colLabels=wrapped_rows[0],
            loc="center",
            cellLoc="left",
        )
        table.auto_set_font_size(False)
        table.set_fontsize(10.5)
        table.scale(1.0, 1.35)

        for (r_idx, c_idx), cell in table.get_celld().items():
            cell.set_edgecolor("#CBD5E1")
            cell.set_linewidth(0.8)
            if r_idx == 0:
                cell.set_facecolor("#0F2942")
                cell.get_text().set_color("white")
                cell.get_text().set_weight("bold")
            else:
                cell.set_facecolor("#F8FAFC" if r_idx % 2 == 0 else "white")
                cell.get_text().set_color("#1E293B")

        buf = io.BytesIO()
        fig.savefig(buf, format="png", bbox_inches="tight", pad_inches=0.12, facecolor="white")
        return buf.getvalue()
    except Exception:
        return None


def extract_media_from_answer(raw_text: str) -> tuple[str, list[tuple[str, bytes]]]:
    """Выделяет Markdown-таблицы и сложные LaTeX-формулы для отправки картинками.

    Возвращает (подготовленный_текст, [(подпись, png_bytes), ...]).
    Простые строчные формулы ($TN$, $U_0$) остаются в тексте для преобразования в Unicode.
    """
    media: list[tuple[str, bytes]] = []
    lines = raw_text.splitlines()
    out_lines: list[str] = []
    i = 0
    table_num = 0

    while i < len(lines):
        if lines[i].lstrip().startswith("|") and i + 1 < len(lines):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                j += 1
            parsed = _parse_markdown_table(lines[i:j])
            if parsed is not None:
                png = render_table_to_png(parsed)
                if png:
                    table_num += 1
                    caption = f"Таблица {table_num}"
                    media.append((caption, png))
                    out_lines.append(f"[{caption} — см. изображение ниже]")
                    i = j
                    continue
        out_lines.append(lines[i])
        i += 1

    text = "\n".join(out_lines)
    formula_num = 0

    def _replace_display(match: re.Match[str]) -> str:
        nonlocal formula_num
        expr = match.group(1).strip()
        png = render_latex_to_png(expr)
        if png:
            formula_num += 1
            caption = f"Формула {formula_num}"
            media.append((caption, png))
            return f"[{caption} — см. изображение ниже]"
        return match.group(0)

    def _replace_inline_if_complex(match: re.Match[str]) -> str:
        nonlocal formula_num
        expr = match.group(1).strip()
        if not is_complex_latex(expr):
            return match.group(0)
        png = render_latex_to_png(expr)
        if png:
            formula_num += 1
            caption = f"Формула {formula_num}"
            media.append((caption, png))
            return f"[{caption}]"
        return match.group(0)

    text = re.sub(r"\$\$(.+?)\$\$", _replace_display, text, flags=re.DOTALL)
    text = re.sub(r"\\\[(.+?)\\\]", _replace_display, text, flags=re.DOTALL)
    text = re.sub(r"\\\((.+?)\\\)", _replace_inline_if_complex, text, flags=re.DOTALL)
    text = re.sub(r"(?<!\\)\$([^\$\n]+?)\$", _replace_inline_if_complex, text)

    return text, media
