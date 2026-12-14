"""Render a Markdown draft as a safe, script-free HTML preview for the reviewer."""

from __future__ import annotations

import html
import json
import re

_HEADING = re.compile(r"^(#{1,3})\s+(.*)$")
_UNORDERED = re.compile(r"^[-*]\s+(.*)$")
_ORDERED = re.compile(r"^\d+[.)]\s+(.*)$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]*)\)")
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")


def _inline(text: str) -> str:
    """Escape first, then recognise a safe subset of inline Markdown."""
    escaped = html.escape(text, quote=True)
    pieces: list[str] = []
    parts = re.split(r"(`[^`]+`)", escaped)
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            pieces.append(f"<code>{part[1:-1]}</code>")
            continue

        def link(match: re.Match[str]) -> str:
            label, url = match.group(1), match.group(2)
            if re.match(r"^https?://", url):
                return f'<a href="{url}" rel="noopener noreferrer">{label}</a>'
            return label

        part = _LINK.sub(link, part)
        part = _BOLD.sub(r"<strong>\1</strong>", part)
        part = _ITALIC.sub(r"<em>\1</em>", part)
        pieces.append(part)
    return "".join(pieces)


def _frontmatter(lines: list[str]) -> tuple[dict[str, str], list[tuple[str, str]], list[str]]:
    title = ""
    tags: list[tuple[str, str]] = []
    if not lines or lines[0].strip() != "---":
        return {"title": title}, tags, lines
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {"title": title}, tags, lines
    block = lines[1:end]
    position = 0
    while position < len(block):
        line = block[position]
        if line.startswith("title:"):
            raw = line[len("title:"):].strip()
            if raw.startswith('"'):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = raw.strip('"')
            elif raw.startswith("'") and raw.endswith("'") and len(raw) > 1:
                parsed = raw[1:-1].replace("''", "'")
            else:
                parsed = raw
            if isinstance(parsed, str):
                title = parsed
        elif line.startswith("tags:"):
            raw = line[len("tags:"):].strip()
            if raw.startswith("["):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = []
                if isinstance(parsed, list):
                    tags = [(str(tag), str(tag)) for tag in parsed if str(tag).strip()]
            elif raw:
                tags.append((raw, raw))
            else:
                while position + 1 < len(block) and block[position + 1].lstrip().startswith("- "):
                    position += 1
                    tag = block[position].strip()[2:].strip()
                    if tag:
                        tags.append((tag, tag))
        position += 1
    return {"title": title}, tags, lines[end + 1:]


def render_preview(markdown_text: str) -> str:
    """Return a complete HTML document for one draft recipe."""
    meta, tags, body = _frontmatter(markdown_text.splitlines())
    title = (meta["title"] or "").strip()
    if not title:
        for line in body:
            if line.startswith("# "):
                title = line[2:].strip()
                break
    document_title = f"{title or 'Untitled recipe'} — Draft preview"

    out: list[str] = []
    section = ""
    list_kind: str | None = None

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    for raw in body:
        line = raw.rstrip()
        heading = _HEADING.match(line)
        unordered = _UNORDERED.match(line)
        ordered = _ORDERED.match(line)
        if not line.strip():
            close_list()
            continue
        if heading:
            close_list()
            level = len(heading.group(1))
            text = _inline(heading.group(2))
            if level == 1:
                title = html.unescape(re.sub(r"<[^>]+>", "", text)) or title
            elif level == 2:
                section = text.lower()
            out.append(f"<h{level}>{text}</h{level}>")
        elif line.strip() in {"---", "***"}:
            close_list()
            out.append("<hr>")
        elif unordered:
            if list_kind != "ul":
                close_list()
                css = ' class="ingredients"' if "ingredient" in section else ""
                out.append(f"<ul{css}>")
                list_kind = "ul"
            out.append(f"<li>{_inline(unordered.group(1))}</li>")
        elif ordered:
            if list_kind != "ol":
                close_list()
                out.append("<ol>")
                list_kind = "ol"
            out.append(f"<li>{_inline(ordered.group(1))}</li>")
        else:
            close_list()
            out.append(f"<p>{_inline(line)}</p>")
    close_list()

    tag_html = "".join(
        f'<span class="preview-tag">{html.escape(text)}</span>' for _, text in tags
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>{html.escape(document_title)}</title>
<style>
  :root {{ color-scheme: light; }}
  body {{ margin: 0; background: #f6f2ea; color: #2e2a24;
         font: 16px/1.6 system-ui, -apple-system, "Segoe UI", sans-serif; }}
  main {{ max-width: 46rem; margin: 1.5rem auto; padding: 1.5rem 2rem;
         background: #fffdf9; border: 1px solid #e4dccb; border-radius: 10px; }}
  .preview-badge {{ display: inline-block; margin: 0 0 1rem; padding: .2rem .6rem;
         border-radius: 999px; background: #ffe8cc; color: #7a4a12; font-size: .8rem; }}
  .preview-tags {{ display: flex; flex-wrap: wrap; gap: .35rem; margin-bottom: .75rem; }}
  .preview-tag {{ padding: .1rem .55rem; border-radius: 999px; background: #efe9dc;
         font-size: .8rem; color: #574c3c; }}
  h1, h2, h3 {{ font-family: Georgia, "Times New Roman", serif; line-height: 1.25; }}
  h1 {{ margin: .2rem 0 1rem; font-size: 2rem; }}
  h2 {{ margin: 1.6rem 0 .6rem; font-size: 1.35rem; border-bottom: 1px solid #e4dccb; padding-bottom: .25rem; }}
  ul.ingredients {{ list-style: none; padding: 0; }}
  ul.ingredients li {{ padding: .35rem 0; border-bottom: 1px dashed #eee4d2; }}
  ul.ingredients li::before {{ content: "☐"; margin-right: .55rem; color: #8a7a63; }}
  ol li {{ margin-bottom: .45rem; }}
  hr {{ border: 0; border-top: 1px solid #e4dccb; margin: 1.25rem 0; }}
  a {{ color: #0b6e63; }}
  code {{ background: #f1ebdf; padding: .05rem .3rem; border-radius: 4px; }}
</style>
</head>
<body>
<main>
<p class="preview-badge">Draft preview — not published yet</p>
<div class="preview-tags">{tag_html}</div>
{''.join(out)}
</main>
</body>
</html>
"""
