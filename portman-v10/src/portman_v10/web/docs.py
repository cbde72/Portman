"""Projektdokumentation (docs/) in der Web-Testoberfläche lesen.

Nur Dateien direkt in ``docs/`` mit Endung .md oder .html; der Name muss in der Liste stehen (kein Pfad aus der URL).
Markdown wird mit einem kleinen, vollständig escapenden Umsetzer dargestellt (Überschriften, Absätze, Listen,
Tabellen, Codeblöcke, Inline-Code, Fett, Links). Keine neue Abhängigkeit, kein rohes HTML aus den Dokumenten.
"""
from __future__ import annotations

from datetime import date, datetime
from html import escape
from pathlib import Path
import re

from markupsafe import Markup


def list_docs(root: Path, external_docs: dict[str, Path] | None = None) -> list[dict]:
    items = []
    if root.is_dir():
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold()):
            if path.is_file() and path.suffix.lower() in {".md", ".html"}:
                items.append({"name": path.name, "kind": path.suffix.lower()[1:], "title": _title(path),
                              "modified": _modified(path)})
    for name, path in (external_docs or {}).items():
        if path.is_file() and path.suffix.lower() in {".md", ".html"}:
            items.append({"name": name, "kind": path.suffix.lower()[1:], "title": _title(path),
                          "modified": _modified(path)})
    items.sort(key=lambda item: item["name"].casefold())
    return items


def _modified(path: Path) -> str:
    """Letzte Änderung der Datei im Arbeitsverzeichnis, deutsch formatiert; ohne lesbaren Zeitstempel „unbekannt“."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%d.%m.%Y %H:%M")
    except (OSError, OverflowError, ValueError):
        return "unbekannt"


def find_doc(root: Path, name: str, external_docs: dict[str, Path] | None = None) -> Path | None:
    if name in (external_docs or {}):
        path = external_docs[name]
        return path if path.is_file() and path.suffix.lower() in {".md", ".html"} else None
    return next((root / item["name"] for item in list_docs(root) if item["name"] == name), None)


def linked_doc(root: Path, source: str, target: str, external_docs: dict[str, Path] | None = None) -> str | None:
    """Name, unter dem ein verlinktes Dokument hier erreichbar ist: zuerst neben der Quelldatei, dann in docs/."""
    external = external_docs or {}
    if source in external:
        sibling = external[source].parent / target
        name = next((name for name, path in external.items() if path == sibling and path.is_file()), None)
        if name:
            return name
    return target if find_doc(root, target, external) is not None else None


MONTHS = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")
_DATE = re.compile(r"\b(\d{1,2})\. ?(" + "|".join(MONTHS) + r") (20\d\d)\b|\b(\d{1,2})\.(\d{1,2})\.(20\d\d)\b")
PROJECT_START = date(2026, 10, 1)


def _task_date(text: str, today: date) -> date | None:
    """Erstes Datum aus der Projektzeit; frühere (z. B. Belegtage) und künftige zählen nicht."""
    for match in _DATE.finditer(text):
        day, month, year = ((match[1], MONTHS.index(match[2]) + 1, match[3]) if match[1] else (match[4], match[5], match[6]))
        try:
            value = date(int(year), int(month), int(day))
        except ValueError:
            continue
        if PROJECT_START <= value <= today:
            return value
    return None


def sort_tasks(text: str, today: date) -> str:
    """Aufgabenliste nur für die Ansicht ordnen: Offenes nach Datum (neueste zuerst), Abgeschlossenes darunter, dann Abschnitte mit Fließtext.

    Das Datum steht in der Aufgabe, ersatzweise in der Überschrift ihres Abschnitts. Es geht keine Zeile verloren."""
    lines = text.replace("\r\n", "\n").split("\n")
    title = lines.pop(0) if lines and lines[0].startswith("# ") else "# Aufgaben"
    heading, heading_date, prose = None, None, []
    tasks: list[tuple[bool, date | None, int, list[str]]] = []
    sections: list[tuple[date | None, str | None, list[str]]] = []
    fenced = False

    def close_section():
        if any(line.strip() for line in prose):
            sections.append((heading_date, heading, list(prose)))
        prose.clear()

    index = 0
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            fenced = not fenced
        match = None if fenced else re.match(r"- \[(.)\] ", line)
        if match:
            block = [line]
            index += 1
            while index < len(lines) and re.match(r"\s+\S", lines[index]):
                block.append(lines[index])
                index += 1
            number = re.search(r"\bV10-(\d+)", line)
            tasks.append((match[1].casefold() == "x", _task_date("\n".join(block), today) or heading_date, int(number[1]) if number else 0, block))
            continue
        if not fenced and re.match(r"#{2,6} ", line):
            close_section()
            heading, heading_date = line.lstrip("#").strip(), _task_date(line, today)
        else:
            prose.append(line)
        index += 1
    close_section()

    def newest_first(day):
        return -(day or date.min).toordinal()

    out = [title, ""]
    for done, caption in ((False, "Offen und in Arbeit"), (True, "Abgeschlossen")):
        chosen = sorted((task for task in tasks if task[0] is done), key=lambda task: (newest_first(task[1]), -task[2]))
        if not chosen:
            continue
        out += [f"## {caption} ({len(chosen)})", ""]
        shown = object()
        for _done, day, _number, block in chosen:
            if day != shown:
                out += ["", "### " + (f"{day.day}. {MONTHS[day.month - 1]} {day.year}" if day else "Ohne Datum"), ""]
                shown = day
            out += block
        out.append("")
    if sections:
        out += ["## Beschreibungen und Nachweise", ""]
        for _day, name, body in sorted(sections, key=lambda section: newest_first(section[0])):
            out += [*([f"### {name}", ""] if name else []), *body, ""]
    return "\n".join(out)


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
                page = doc_url(name)
                if page is None:  # nicht freigegebenes oder fehlendes Dokument: Text statt totem Link
                    return label
                href = page + (f"#{anchor}" if anchor else "")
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


# Abhakbare Checklisten (Nutzerauftrag 14. Dezember 2026): Ein HTML-Dokument markiert abhakbare Punkte als
# <tr data-punkt="kennung">…</tr>. Die Haken des Nutzers liegen außerhalb des Repos in einer JSON-Datei
# (data/doku-haken.json, gitignoriert) und werden beim Ausliefern in die Zeilen eingesetzt; Agenten lesen sie
# dort aus und übernehmen sie mit Datum dauerhaft in das Dokument (AGENTS.md, „Offene Punkte pflegen“).
_ROW = re.compile(r'<tr data-punkt="([a-z0-9][a-z0-9-]{0,63})"([^>]*)>(.*?)</tr>', re.S)
_HEADING = re.compile(r"<h2[^>]*>(.*?)</h2>", re.S)


def _plain(fragment: str) -> str:
    from html import unescape
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def checklist_items(text: str) -> list[dict]:
    """Abhakbare Punkte eines HTML-Dokuments in Dokumentreihenfolge: Kennung, Abschnitt, Titel, seit, im Dokument erledigt."""
    headings = [(match.start(), _plain(match.group(1))) for match in _HEADING.finditer(text)]
    items = []
    for match in _ROW.finditer(text):
        section = next((title for start, title in reversed(headings) if start < match.start()), "")
        cells = re.findall(r"<td[^>]*>(.*?)</td>", match.group(3), re.S)
        title = re.search(r"<strong>(.*?)</strong>", match.group(3), re.S)
        dates = re.findall(r'<td class="date[^"]*">(.*?)</td>', match.group(3), re.S)
        items.append({"id": match.group(1), "section": section,
                      "title": _plain(title.group(1)) if title else _plain(cells[1] if len(cells) > 1 else ""),
                      "text": _plain(cells[2]) if len(cells) > 2 else "",
                      "since": _plain(dates[0]) if dates else "",
                      "done_in_document": 'class="done"' in match.group(2)})
    return items


def load_ticks(path: Path, name: str) -> dict[str, str]:
    """Gespeicherte Haken eines Dokuments: Kennung → Datum (ISO). Fehlende oder kaputte Datei = keine Haken."""
    import json
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get(name, {}) if isinstance(data, dict) else {}
    return {key: str(value.get("erledigt_am", "")) for key, value in entries.items()
            if isinstance(value, dict) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value.get("erledigt_am", "")))}


def save_ticks(path: Path, name: str, checked: set[str], valid_ids: set[str], today: str) -> dict[str, str]:
    """Setzt die Haken eines Dokuments: neu gesetzte erhalten das heutige Datum, bestehende behalten ihres,
    entfernte werden gelöscht. Unbekannte Kennungen werden ignoriert; andere Dokumente bleiben unverändert."""
    import json
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data = data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        data = {}
    before = load_ticks(path, name)
    ticks = {key: before.get(key, today) for key in sorted(checked & valid_ids)}
    data[name] = {key: {"erledigt_am": value} for key, value in ticks.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)
    return ticks


def german_date(iso: str) -> str:
    return f"{iso[8:10]}.{iso[5:7]}.{iso[0:4]}" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso) else iso


def apply_ticks(text: str, ticks: dict[str, str]) -> str:
    """Setzt gespeicherte Haken in die Zeilen ein (Kästchen, „erledigt am“ mit „(Haken)“-Vermerk). Zeilen, die im
    Dokument selbst schon erledigt sind, bleiben unverändert."""
    def row(match: re.Match) -> str:
        key, attributes, inner = match.groups()
        if key not in ticks or 'class="done"' in attributes:
            return match.group(0)
        inner = inner.replace('type="checkbox"', 'type="checkbox" checked', 1)
        inner = re.sub(r'(<td class="date erledigt">)(.*?)(</td>)',
                       lambda cell: f"{cell.group(1)}{german_date(ticks[key])} (Haken){cell.group(3)}", inner, count=1, flags=re.S)
        return f'<tr data-punkt="{key}"{attributes} class="done">{inner}</tr>'
    return _ROW.sub(row, text)
