"""Formal Markdown-to-HTML renderer tailored for Qt QTextBrowser (Light & Dark themes).

Provides publication-grade rendering of headings, GFM tables (with header fill,
zebra striping, cell padding, and column alignment), nested/flat lists, callouts,
fenced code blocks, inline formatting, and clickable citation pill badges.
"""

from __future__ import annotations

from html import escape
import re

from ..core.verifier import CITATION, CITE_WRAPPER

_TABLE_SEP_RE = re.compile(r"^[ \t]*\|?(?:[ \t]*:?-{2,}:?[ \t]*\|)+[ \t]*:?-{2,}:?[ \t]*\|?[ \t]*$")
_HEADING_RE = re.compile(r"^[ \t]*(#{1,4})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_HR_RE = re.compile(r"^[ \t]*(?:---+|\*\*\*+|___+)[ \t]*$")
_UL_RE = re.compile(r"^([ \t]*)[-*+•][ \t]+(.+)$")
_OL_RE = re.compile(r"^([ \t]*)(\d{1,3})[.)][ \t]+(.+)$")
_BQ_RE = re.compile(r"^[ \t]*>[ \t]?(.*)$")
_FENCE_RE = re.compile(r"^[ \t]*```([A-Za-z0-9_+-]*)[ \t]*$")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_STRIKE_RE = re.compile(r"~~(.+?)~~")


def theme_palette(dark: bool = False) -> dict[str, str]:
    if dark:
        return {
            "text": "#eae6f7",
            "muted": "#a79ec2",
            "heading": "#f4f0ff",
            "heading_accent": "#b89eff",
            "accent": "#9b82ff",
            "border": "#363052",
            "hr": "#2e2947",
            "th_bg": "#272240",
            "th_fg": "#f0ecff",
            "row_even": "#1a1728",
            "row_odd": "#201c31",
            "quote_bg": "#1e1b2f",
            "quote_fg": "#cfc8e8",
            "code_bg": "#1c192b",
            "code_fg": "#e2dcff",
            "cite_bg": "#2e2554",
            "cite_fg": "#c8b6ff",
            "user_bg": "#282245",
            "user_fg": "#f2efff",
            "user_border": "#413770",
            "notice_bg": "#2e2518",
            "notice_border": "#8a6730",
            "notice_fg": "#f5d79b",
            "badge_bg": "#282245",
            "badge_fg": "#c4b2ff",
        }
    return {
        "text": "#2c2540",
        "muted": "#6e6582",
        "heading": "#241942",
        "heading_accent": "#4c32a8",
        "accent": "#6246c2",
        "border": "#dcd4ec",
        "hr": "#e8e2f3",
        "th_bg": "#f1ecfc",
        "th_fg": "#2f2056",
        "row_even": "#ffffff",
        "row_odd": "#faf8fe",
        "quote_bg": "#f7f4fc",
        "quote_fg": "#4d4266",
        "code_bg": "#f4f1fa",
        "code_fg": "#372760",
        "cite_bg": "#eee7fc",
        "cite_fg": "#4f34b0",
        "user_bg": "#f2ecfc",
        "user_fg": "#2f2056",
        "user_border": "#dfd3f5",
        "notice_bg": "#fff8eb",
        "notice_border": "#e0a94c",
        "notice_fg": "#7a5210",
        "badge_bg": "#f1ecfc",
        "badge_fg": "#5338b2",
    }


def normalize_markdown(text: str) -> str:
    """Clean minor LLM Markdown glitches so tables, lists, and bold spans render cleanly."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = CITE_WRAPPER.sub("", text)
    cleaned_lines: list[str] = []
    for raw in text.split("\n"):
        line = raw
        # Clean stray unclosed bold markers on a single line (skip code fences)
        if not line.strip().startswith("```") and line.count("**") % 2 == 1:
            idx = line.rfind("**")
            line = line[:idx] + line[idx + 2:]
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines).strip()


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _parse_alignments(sep_line: str, width: int) -> list[str]:
    cells = _split_table_row(sep_line)
    aligns: list[str] = []
    for i in range(width):
        token = cells[i].strip() if i < len(cells) else "---"
        if token.startswith(":") and token.endswith(":"):
            aligns.append("center")
        elif token.endswith(":"):
            aligns.append("right")
        else:
            aligns.append("left")
    return aligns


def _is_table_line(line: str) -> bool:
    s = line.strip()
    return "|" in s and len(s) >= 3 and not _HEADING_RE.match(s)


def _render_inline(
    text: str,
    palette: dict[str, str],
    linkable: set[int] | dict[int, object] | None = None,
    citation_prefix: str = "cite:",
) -> str:
    """Escape HTML and format inline code, links, bold, italic, strikethrough, and citation pills."""
    tokens: list[str] = []

    def stash(html_fragment: str) -> str:
        key = f"\x00TOK{len(tokens)}\x00"
        tokens.append(html_fragment)
        return key

    # 1. Inline code first so contents are never parsed as bold/links
    def repl_code(m: re.Match) -> str:
        inner = escape(m.group(1))
        return stash(
            f"<code style=\"background-color:{palette['code_bg']}; color:{palette['code_fg']}; "
            f"font-family:Consolas,'Cascadia Mono',monospace; font-size:13px; padding:1px 4px;\">{inner}</code>"
        )

    work = _INLINE_CODE_RE.sub(repl_code, text)

    # 2. Markdown links [label](href)
    def repl_link(m: re.Match) -> str:
        label = escape(m.group(1).replace(r"\[", "[").replace(r"\]", "]"))
        href = escape(m.group(2), quote=True)
        return stash(
            f"<a href=\"{href}\" style=\"color:{palette['accent']}; text-decoration:none; font-weight:600;\">{label}</a>"
        )

    work = _LINK_RE.sub(repl_link, work)

    # 3. Escape remaining HTML characters
    work = escape(work)

    # 4. Clickable citation pills [n]
    linkable_set = set(linkable) if linkable else set()

    def repl_cite(m: re.Match) -> str:
        num = int(m.group(1))
        if num in linkable_set:
            href = escape(f"{citation_prefix}{num}", quote=True)
            return stash(
                f"&nbsp;<a href=\"{href}\" style=\"background-color:{palette['cite_bg']}; "
                f"color:{palette['cite_fg']}; text-decoration:none; font-weight:700; "
                f"font-size:12px;\">&nbsp;[{num}]&nbsp;</a>"
            )
        return f"[{num}]"

    work = CITATION.sub(repl_cite, work)

    # 5. Bold, italic, strikethrough
    work = _BOLD_RE.sub(lambda m: f"<strong style=\"color:{palette['heading']};\">{m.group(1)}</strong>", work)
    work = _STRIKE_RE.sub(r"<s>\1</s>", work)
    work = _ITALIC_RE.sub(r"<em>\1</em>", work)

    # 6. Restore stashed HTML tokens
    for idx, fragment in enumerate(tokens):
        work = work.replace(f"\x00TOK{idx}\x00", fragment)
    return work


def markdown_to_html(
    text: str,
    *,
    dark: bool = False,
    linkable: set[int] | dict[int, object] | None = None,
    citation_prefix: str = "cite:",
    unverified: bool = False,
    blocked_count: int = 0,
    review_link: str = "qa-review:blocked",
) -> str:
    """Convert Markdown text into formal, styled HTML suitable for Qt QTextBrowser."""
    p = theme_palette(dark)
    normalized = normalize_markdown(text)
    lines = normalized.split("\n") if normalized else []
    blocks: list[str] = []

    if unverified:
        blocks.append(
            f"<table width=\"100%\" border=\"0\" cellspacing=\"0\" cellpadding=\"8\" "
            f"style=\"margin-bottom:10px; background-color:{p['notice_bg']}; "
            f"border:1px solid {p['notice_border']}; border-collapse:collapse;\">"
            f"<tr><td style=\"border:none; color:{p['notice_fg']}; font-size:12.5px; font-weight:600;\">"
            f"当前回答未启用引用核验，请结合右侧原文复核关键信息。</td></tr></table>"
        )

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # 1. Fenced code block
        fence_m = _FENCE_RE.match(line)
        if fence_m:
            code_lines: list[str] = []
            i += 1
            while i < n and not _FENCE_RE.match(lines[i]):
                code_lines.append(lines[i])
                i += 1
            if i < n:
                i += 1
            code_body = escape("\n".join(code_lines))
            blocks.append(
                f"<table width=\"100%\" border=\"0\" cellspacing=\"0\" cellpadding=\"10\" "
                f"style=\"margin-top:8px; margin-bottom:12px; background-color:{p['code_bg']}; "
                f"border:1px solid {p['border']}; border-collapse:collapse;\">"
                f"<tr><td style=\"border:none;\"><pre style=\"margin:0; font-family:Consolas,'Cascadia Mono',monospace; "
                f"font-size:13px; color:{p['code_fg']}; white-space:pre-wrap;\">{code_body}</pre></td></tr></table>"
            )
            continue

        # 2. Horizontal rule
        if _HR_RE.match(stripped):
            blocks.append(f"<hr style=\"border:none; border-top:1px solid {p['hr']}; margin:12px 0;\" />")
            i += 1
            continue

        # 3. Heading
        head_m = _HEADING_RE.match(line)
        if head_m:
            level = len(head_m.group(1))
            content = _render_inline(head_m.group(2), p, linkable, citation_prefix)
            if level == 1:
                blocks.append(
                    f"<p style=\"font-size:18px; font-weight:700; color:{p['heading']}; "
                    f"margin-top:14px; margin-bottom:8px; line-height:140%;\">{content}</p>"
                )
            elif level == 2:
                blocks.append(
                    f"<p style=\"font-size:16.5px; font-weight:700; color:{p['heading']}; "
                    f"margin-top:14px; margin-bottom:7px; line-height:140%;\">{content}</p>"
                )
            elif level == 3:
                blocks.append(
                    f"<p style=\"font-size:15px; font-weight:700; color:{p['heading_accent']}; "
                    f"margin-top:12px; margin-bottom:6px; line-height:140%;\">{content}</p>"
                )
            else:
                blocks.append(
                    f"<p style=\"font-size:14px; font-weight:700; color:{p['heading']}; "
                    f"margin-top:10px; margin-bottom:5px; line-height:140%;\">{content}</p>"
                )
            i += 1
            continue

        # 4. GFM Table
        if _is_table_line(line) and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            header_cells = _split_table_row(line)
            sep_line = lines[i + 1]
            i += 2
            body_rows: list[list[str]] = []
            while i < n and _is_table_line(lines[i]) and not _TABLE_SEP_RE.match(lines[i]):
                body_rows.append(_split_table_row(lines[i]))
                i += 1
            width = max([len(header_cells), *(len(r) for r in body_rows)], default=1)
            header_cells += [""] * (width - len(header_cells))
            aligns = _parse_alignments(sep_line, width)
            rows_html = [
                f"<table width=\"100%\" cellspacing=\"0\" cellpadding=\"7\" "
                f"style=\"border-collapse:collapse; margin-top:8px; margin-bottom:14px; "
                f"border:1px solid {p['border']}; font-size:13.5px;\">"
            ]
            rows_html.append("<thead><tr>")
            for col_idx, cell in enumerate(header_cells):
                al = aligns[col_idx]
                rendered = _render_inline(cell, p, linkable, citation_prefix)
                rows_html.append(
                    f"<th align=\"{al}\" style=\"background-color:{p['th_bg']}; color:{p['th_fg']}; "
                    f"font-weight:700; border:1px solid {p['border']}; padding:7px 10px; "
                    f"text-align:{al};\">{rendered}</th>"
                )
            rows_html.append("</tr></thead><tbody>")
            for r_idx, r_cells in enumerate(body_rows):
                padded = r_cells + [""] * (width - len(r_cells))
                bg = p["row_even"] if r_idx % 2 == 0 else p["row_odd"]
                rows_html.append("<tr>")
                for col_idx, cell in enumerate(padded):
                    al = aligns[col_idx]
                    rendered = _render_inline(cell, p, linkable, citation_prefix)
                    rows_html.append(
                        f"<td align=\"{al}\" style=\"background-color:{bg}; color:{p['text']}; "
                        f"border:1px solid {p['border']}; padding:6px 10px; line-height:150%; "
                        f"text-align:{al};\">{rendered}</td>"
                    )
                rows_html.append("</tr>")
            rows_html.append("</tbody></table>")
            blocks.append("".join(rows_html))
            continue

        # 5. Blockquote / Callout (supports nested Markdown tables and lists)
        if _BQ_RE.match(line):
            q_lines: list[str] = []
            while i < n and _BQ_RE.match(lines[i]):
                q_lines.append(_BQ_RE.match(lines[i]).group(1))
                i += 1
            inner_md = "\n".join(q_lines).strip()
            has_nested_struct = any(
                _TABLE_SEP_RE.match(ln) or _HEADING_RE.match(ln) or _UL_RE.match(ln) or _OL_RE.match(ln)
                for ln in q_lines
            )
            if has_nested_struct:
                body = markdown_to_html(
                    inner_md, dark=dark, linkable=linkable, citation_prefix=citation_prefix,
                )
            else:
                body = "<br/>".join(_render_inline(ql, p, linkable, citation_prefix) for ql in q_lines if ql.strip())
            blocks.append(
                f"<table width=\"100%\" border=\"0\" cellspacing=\"0\" cellpadding=\"9\" "
                f"style=\"margin-top:6px; margin-bottom:10px; background-color:{p['quote_bg']}; "
                f"border:none; border-left:3px solid {p['accent']}; border-collapse:collapse;\">"
                f"<tr><td style=\"border:none; color:{p['quote_fg']}; font-size:13.5px; line-height:155%;\">{body}</td></tr></table>"
            )
            continue

        # 6. Unordered list
        if _UL_RE.match(line):
            items_html: list[str] = []
            while i < n and _UL_RE.match(lines[i]):
                m = _UL_RE.match(lines[i])
                item_text = _render_inline(m.group(2), p, linkable, citation_prefix)
                items_html.append(f"<li style=\"margin-bottom:5px; line-height:160%; color:{p['text']};\">{item_text}</li>")
                i += 1
            blocks.append(
                f"<ul style=\"margin-top:4px; margin-bottom:10px; padding-left:20px;\">{''.join(items_html)}</ul>"
            )
            continue

        # 7. Ordered list
        if _OL_RE.match(line):
            items_html = []
            while i < n and _OL_RE.match(lines[i]):
                m = _OL_RE.match(lines[i])
                item_text = _render_inline(m.group(3), p, linkable, citation_prefix)
                items_html.append(f"<li style=\"margin-bottom:5px; line-height:160%; color:{p['text']};\">{item_text}</li>")
                i += 1
            blocks.append(
                f"<ol style=\"margin-top:4px; margin-bottom:10px; padding-left:22px;\">{''.join(items_html)}</ol>"
            )
            continue

        # 8. Regular paragraph (merge consecutive plain text lines)
        para_lines: list[str] = [stripped]
        i += 1
        while i < n:
            nxt = lines[i]
            ns = nxt.strip()
            if (
                not ns
                or _HEADING_RE.match(nxt)
                or _HR_RE.match(ns)
                or _UL_RE.match(nxt)
                or _OL_RE.match(nxt)
                or _BQ_RE.match(nxt)
                or _FENCE_RE.match(nxt)
                or (_is_table_line(nxt) and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]))
            ):
                break
            para_lines.append(ns)
            i += 1
        rendered_para = "<br/>".join(_render_inline(pl, p, linkable, citation_prefix) for pl in para_lines)
        blocks.append(
            f"<p style=\"margin-top:4px; margin-bottom:10px; line-height:165%; color:{p['text']};\">{rendered_para}</p>"
        )

    if blocked_count > 0:
        href = escape(review_link, quote=True)
        blocks.append(
            f"<p style=\"margin-top:8px; margin-bottom:4px; font-size:12.5px;\">"
            f"<a href=\"{href}\" style=\"color:{p['muted']}; text-decoration:none;\">"
            f"查看被引用核验拦截的内容（{blocked_count} 条） &rarr;</a></p>"
        )

    return (
        f"<div style=\"font-size:14.5px; color:{p['text']}; line-height:160%;\">"
        f"{''.join(blocks)}</div>"
    )


def render_turn_header_html(question: str, *, assistant_label: str = "知源", badge: str = "", dark: bool = False) -> str:
    """Render a clean user question pill + assistant label row without any table grid artifacts."""
    p = theme_palette(dark)
    q_html = escape(question).replace("\n", "<br/>")
    badge_html = (
        f"&nbsp;&nbsp;<span style=\"background-color:{p['badge_bg']}; color:{p['badge_fg']}; "
        f"font-size:11.5px; font-weight:600;\">&nbsp;{escape(badge)}&nbsp;</span>"
        if badge else ""
    )
    return (
        f"<div style=\"margin-top:18px; margin-bottom:10px;\">"
        f"<table width=\"100%\" border=\"0\" cellspacing=\"0\" cellpadding=\"10\" "
        f"style=\"border:none; border-left:3px solid {p['accent']}; background-color:{p['user_bg']}; "
        f"border-collapse:collapse;\">"
        f"<tr><td style=\"border:none; color:{p['user_fg']}; font-size:14.5px; font-weight:600; line-height:150%;\">"
        f"<span style=\"color:{p['muted']}; font-size:11.5px; font-weight:600;\">提问</span><br/>"
        f"{q_html}"
        f"</td></tr></table>"
        f"</div>"
        f"<p style=\"margin-top:6px; margin-bottom:6px; font-size:13px; font-weight:700; color:{p['heading_accent']};\">"
        f"{escape(assistant_label)}{badge_html}</p>"
    )
