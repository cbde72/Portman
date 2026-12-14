"""Projektdokumentation (docs/) in der Web-Testoberfläche lesen.

Nur Dateien direkt in ``docs/`` mit Endung .md oder .html; der Name muss in der Liste stehen (kein Pfad aus der URL).
Markdown wird mit einem kleinen, vollständig escapenden Umsetzer dargestellt (Überschriften, Absätze, Listen,
Tabellen, Codeblöcke, Inline-Code, Fett, Links). Keine neue Abhängigkeit, kein rohes HTML aus den Dokumenten.
"""
from __future__ import annotations

from datetime import datetime
from html import escape
from pathlib import Path
import re

from markupsafe import Markup


def list_docs(root: Path) -> list[dict]:
    items = []
    if root.is_dir():
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if path.is_file() and path.suffix.lower() in {".md", ".html"}:
                items.append({"name": path.name, "kind": path.suffix.lower()[1:], "title": _title(path),
                              "modified": _modified(path)})
    return items


def _modified(path: Path) -> str:
    """Letzte Änderung der Datei im Arbeitsverzeichnis, deutsch formatiert; ohne lesbaren Zeitstempel „unbekannt“."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return "unbekannt"


def find_doc(root: Path, name: str) -> Path | None:
    return next((root / item["name"] for item in list_docs(root) if item["name"] == name), None)


def _title(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return path.stem
    if path.suffix.lower() == ".md":
        match = re.search(r"^#\s+(.+)$", text, re.M)
    else:
        match = re.search(r"<title>(.*?)</title>", text, re.S | re.I)
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else path.stem


def _slug(text: str, used: set[str]) -> str:
    base = re.sub(r"[^\w\- ]", "", text.casefold()).strip().replace(" ", "-") or "abschnitt"
    slug, index = base, 2
    while slug in used:
        slug, index = f"{base}-{index}", index + 1
    used.add(slug)
    return slug


def _inline(text: str, doc_url) -> str:
    """Escapt zuerst; danach nur Code, Fett und Links (Ziele: http(s), #Anker, docs/*.md|html)."""
    parts = re.split(r"(`[^`]+`)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<code>{escape(part[1:-1])}</code>")
            continue
        value = escape(part, quote=False)

        def link(match):
            label, target = match.group(1), match.group(2).replace("&amp;", "&")
            name, _sep, anchor = target.partition("#")
            if re.match(r"https?://", target):
                href = target
            elif not name and anchor:
                href = "#" + anchor
            elif re.fullmatch(r"[\w.\-]+\.(?:md|html)", name):
                href = doc_url(name) + (f"#{anchor}" if anchor else "")
            else:
                return label
            return f'<a href="{escape(href)}">{label}</a>'

        value = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link, value)
        value = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", value)
        out.append(value)
    return "".join(out)


def render_markdown(text: str, doc_url) -> Markup:
    lines = text.replace("\r\n", "\n").split("\n")
    html: list[str] = []
    used: set[str] = set()
    paragraph: list[str] = []
    index = 0

    def flush():
        if paragraph:
            html.append("<p>" + _inline(" ".join(item.strip() for item in paragraph), doc_url) + "</p>")
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            flush()
            code = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code.append(lines[index])
                index += 1
            html.append("<pre><code>" + escape("\n".join(code)) + "</code></pre>")
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            flush()
            level = len(heading.group(1))
            html.append(f'<h{level} id="{_slug(heading.group(2), used)}">{_inline(heading.group(2), doc_url)}</h{level}>')
            index += 1
            continue
        if line.lstrip().startswith("|") and index + 1 < len(lines) and re.match(r"^\s*\|[\s:\-|]+\|\s*$", lines[index + 1]):
            flush()

            def cells(row):
                return [cell.strip() for cell in row.strip().strip("|").split("|")]

            head = cells(line)
            index += 2
            rows = []
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                rows.append(cells(lines[index]))
                index += 1
            html.append('<div class="table-scroll"><table><thead><tr>' + "".join(f"<th>{_inline(cell, doc_url)}</th>" for cell in head)
                        + "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{_inline(cell, doc_url)}</td>" for cell in row)
                                                           + "</tr>" for row in rows) + "</tbody></table></div>")
            continue
        item = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", line)
        if item:
            flush()
            ordered = item.group(2)[0].isdigit()
            entries = []
            while index < len(lines):
                current = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", lines[index])
                if current:
                    entries.append(current.group(3))
                elif lines[index].strip() and lines[index].startswith((" ", "\t")) and entries:
                    entries[-1] += " " + lines[index].strip()
                else:
                    break
                index += 1

            def entry(value):
                box = re.match(r"^\[([ x~])\]\s+(.*)$", value)
                if box:
                    mark = {"x": "☑", " ": "☐", "~": "◐"}[box.group(1)]
                    return f"{mark} " + _inline(box.group(2), doc_url)
                return _inline(value, doc_url)

            tag = "ol" if ordered else "ul"
            html.append(f"<{tag}>" + "".join(f"<li>{entry(value)}</li>" for value in entries) + f"</{tag}>")
            continue
        if not line.strip():
            flush()
        elif re.match(r"^\s*(-{3,}|\*{3,})\s*$", line):
            flush()
            html.append("<hr>")
        else:
            paragraph.append(line)
        index += 1
    flush()
    return Markup("\n".join(html))
