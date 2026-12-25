"""Fingerabdruck des Rechencodes (V10-376): gespeicherte Ergebnisse verfallen nur, wenn sich Code ändert, den die
vorberechneten Ansichten erreichen können.

Ausgangspunkt sind die Methoden des Importworkflows, die ``_stored`` aufrufen. Von dort werden Namen modulgenau
aufgelöst; Methoden zählen, sobald ihre Klasse erzeugt oder genannt wird; von SQLite aufgerufene Funktionen zählen immer. Im Zweifel gehört Code dazu. Kommentare und
Docstrings zählen nicht. ``tests/test_code_fingerprint.py`` prüft an einem echten Rechenlauf, dass keine ausgeführte
Funktion fehlt. Scheitert die Auswertung, gilt wie früher die Prüfsumme aller Module."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

ENTRY_MODULE = "infrastructure/import_workflow.py"
ENTRY_CALL = "_stored"
SQL_CALLBACKS = ("create_function", "create_aggregate", "create_collation")  # diesen Code ruft SQLite auf
SERVICES = ("ImportWorkflow", "SQLiteStore")  # bestehen vor jeder Rechnung; ihr Aufbau selbst rechnet nichts
# Randmodule ohne Rechnung: Abruf, Ablage, Import und Oberflächen.
PERIPHERY = (
    "tray.py", "document_sorter_gui.py", "application/fake_service.py", "application/document_sorter.py",
    "infrastructure/background.py", "infrastructure/http_api.py", "infrastructure/backup.py", "infrastructure/document_",
    "infrastructure/parser_adapter.py", "infrastructure/online_", "infrastructure/windows_credentials.py",
    "infrastructure/file_credentials.py",
    "infrastructure/statement_crypto.py", "infrastructure/openfigi.py", "infrastructure/gleif.py",
    "infrastructure/preview_codec.py", "infrastructure/result_store.py", "infrastructure/server_sync_",
    "application/server_sync.py",
)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(slots=True, eq=False)
class Unit:
    """Kleinster geprüfter Baustein: Funktion, Methode, Klassenrumpf, Import oder Modulanweisung."""
    module: str
    name: str
    owner: str | None      # Klasse einer Methode bzw. der Klassenrumpf selbst
    kind: str              # name, class, member, property
    binds: frozenset
    nodes: list
    first: int
    last: int


def source_files(root: Path) -> list[tuple[str, bytes]]:
    """Alle Module ohne Weboberfläche; sie enthält keine Rechnung."""
    return [(path.relative_to(root).as_posix(), path.read_bytes()) for path in sorted(root.rglob("*.py"))
            if path.relative_to(root).parts[0] not in ("web", "__pycache__")]


def raw_digest(files) -> str:
    digest = sha256()
    for name, content in files:
        digest.update(name.encode("utf-8"))
        digest.update(content)
    return digest.hexdigest()[:16]


def calculation_digest(files) -> str:
    digest = sha256()
    lines = sorted(f"{unit.module}|{unit.name}|" + "".join(ast.dump(node) for node in unit.nodes) for unit in reachable_units(files))
    if not lines:
        raise ValueError("kein Rechencode gefunden")
    for line in lines:
        digest.update(line.encode("utf-8"))
    return digest.hexdigest()[:16]


def _strip_docstrings(tree) -> None:
    for node in ast.walk(tree):
        if (isinstance(node, (*_FUNCTIONS, ast.ClassDef, ast.Module)) and node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant) and isinstance(node.body[0].value.value, str)):
            node.body = node.body[1:] or [ast.Pass()]


def _stores(node) -> frozenset:
    return frozenset(item.id for item in ast.walk(node) if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store))


def _loads(nodes):
    """(Namen, Attribute von self/cls, übrige Attribute, Zeichenketten). Annotationen rufen nichts auf und zählen nicht."""
    names, own, attributes, texts = set(), set(), set(), set()
    todo = list(nodes)
    while todo:
        node = todo.pop()
        if node is None:
            continue
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                own.add(node.attr)
                continue
            attributes.add(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
            texts.add(node.value)
        if isinstance(node, ast.AnnAssign):
            todo += [node.target, node.value]
        elif isinstance(node, _FUNCTIONS):
            todo += [*node.decorator_list, *node.args.defaults, *node.args.kw_defaults, *node.body]
        else:
            todo += ast.iter_child_nodes(node)
    return names, own, attributes, texts


def _units(files) -> list[Unit]:
    result: list[Unit] = []

    def add(module, name, owner, kind, binds, nodes):
        lines = [item.lineno for node in nodes for item in (node, *getattr(node, "decorator_list", ())) if hasattr(item, "lineno")]
        ends = [getattr(node, "end_lineno", None) or 0 for node in nodes]
        result.append(Unit(module, name, owner, kind, frozenset(binds), nodes, min(lines, default=0), max(ends, default=0)))

    for module, content in files:
        if module.startswith(PERIPHERY):
            continue
        tree = ast.parse(content)
        _strip_docstrings(tree)
        for node in tree.body:
            if isinstance(node, _FUNCTIONS):
                add(module, node.name, None, "name", {node.name}, [node])
            elif isinstance(node, ast.ClassDef):
                methods = [item for item in node.body if isinstance(item, _FUNCTIONS)]
                rest = [item for item in node.body if not isinstance(item, _FUNCTIONS)]
                special = [item for item in methods if item.name.startswith("__")]
                add(module, node.name, node.name, "class", {node.name},
                    [*node.bases, *(item.value for item in node.keywords), *node.decorator_list, *rest, *special])
                for item in rest:  # Klassenkonstanten; annotierte Felder stehen im Klassenrumpf
                    if not isinstance(item, ast.AnnAssign) and _stores(item):
                        add(module, f"{node.name}={min(_stores(item))}", node.name, "member", _stores(item), [item])
                for item in methods:
                    if item not in special:
                        is_property = any("property" in ast.dump(decorator) for decorator in item.decorator_list)
                        add(module, f"{node.name}.{item.name}", node.name, "property" if is_property else "member", {item.name}, [item])
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    bound = (alias.asname or alias.name).split(".")[0]
                    single = ast.ImportFrom(getattr(node, "module", None), [alias], getattr(node, "level", 0))
                    add(module, f"import {bound}", None, "name", {bound}, [single])
            elif not isinstance(node, ast.Pass):
                add(module, "Anweisung", None, "name", _stores(node) or {"*"}, [node])
    return result


def _import_targets(node: ast.ImportFrom, module: str) -> tuple[str, ...]:
    """Mögliche Dateien des Projektmoduls, aus dem importiert wird; leer bei fremden Paketen."""
    base = node.module or ""
    if node.level:
        package = ["portman_v10", *module.split("/")[:-1]]
        base = ".".join([*package[:len(package) - node.level + 1], *([base] if base else [])])
    if base != "portman_v10" and not base.startswith("portman_v10."):
        return ()
    path = base.removeprefix("portman_v10").strip(".").replace(".", "/")
    return (f"{path}.py", f"{path}/__init__.py" if path else "__init__.py")


def reachable_units(files) -> list[Unit]:
    units = _units(files)
    local: dict = {}         # (Modul, Name) → Bausteine
    functions: dict = {}     # Name → Funktionen und Konstanten aller Module, für modul.funktion
    members: dict = {}       # Name → Methoden aller Klassen
    own: dict = {}           # (Modul, Klasse, Name) → Methoden
    inheriting: set = set()  # Klassen mit Basisklasse und ihre Basen: self.x kann überall liegen
    for unit in units:
        if unit.kind == "class":
            for base in unit.nodes:
                if isinstance(base, ast.Name):
                    inheriting |= {base.id, unit.owner}
        for name in unit.binds:
            if unit.kind in ("name", "class"):
                local.setdefault((unit.module, name), []).append(unit)
                if unit.kind == "name" and not unit.name.startswith("import "):
                    functions.setdefault(name, []).append(unit)
            else:
                members.setdefault(name, []).append(unit)
                own.setdefault((unit.module, unit.owner, name), []).append(unit)
    by_module: dict = {}
    for unit in units:
        if unit.binds == {"*"}:
            by_module.setdefault(unit.module, []).append(unit)

    reached: dict[int, Unit] = {}
    todo: list[Unit] = []
    live: set = set()
    waiting: dict = {}  # genannte Methoden noch nicht erzeugter Klassen

    def revive(owner) -> None:
        if owner not in live:
            live.add(owner)
            push(waiting.pop(owner, ()))

    def push(items) -> None:
        for unit in items:
            if id(unit) not in reached:
                reached[id(unit)] = unit
                todo.append(unit)
                if unit.kind == "class":
                    revive((unit.module, unit.owner))

    def push_members(items) -> None:
        for unit in items:
            owner = (unit.module, unit.owner)
            if owner in live:
                push((unit,))
            else:
                waiting.setdefault(owner, []).append(unit)

    classes = {unit.owner: unit for unit in units if unit.kind == "class"}
    for unit in list(classes.values()):
        if unit.owner in SERVICES:
            revive((unit.module, unit.owner))
            # Helfer, die der Dienst bei seinem Aufbau anlegt, bestehen während der Rechnung ebenfalls schon.
            for node in unit.nodes:
                if isinstance(node, _FUNCTIONS) and node.name == "__init__":
                    push(classes[name] for name in _loads([node])[0] if name in classes)
    for unit in units:
        calls = {node.func.attr for item in unit.nodes for node in ast.walk(item)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        if unit.module == ENTRY_MODULE and unit.owner in SERVICES and ENTRY_CALL in calls:
            push((unit,))
        elif calls.intersection(SQL_CALLBACKS):
            push((unit,))
            for name in _loads(unit.nodes)[0]:  # step und finalize einer Aggregatklasse nennt niemand sonst
                if any(found.kind == "class" for found in local.get((unit.module, name), ())):
                    push(item for item in units if (item.module, item.owner) == (unit.module, name))

    seen_modules: set = set()
    while todo:
        unit = todo.pop()
        names, mine, attributes, texts = _loads(unit.nodes)
        for item in unit.nodes:
            for node in ast.walk(item):
                if isinstance(node, ast.ImportFrom):
                    for target in _import_targets(node, unit.module):
                        for alias in node.names:
                            push(local.get((target, alias.name), ()))
        for name in names:
            push(local.get((unit.module, name), ()))
        for name in mine:
            found = own.get((unit.module, unit.owner, name))
            if found and unit.owner not in inheriting:
                push(found)
            else:
                push_members(members.get(name, ()))
        for name in attributes:
            push_members(members.get(name, ()))
            push(functions.get(name, ()))
        for name in texts:  # getattr(wert, "kennzahl") erreicht Eigenschaften
            push_members(item for item in members.get(name, ()) if item.kind == "property")
        if unit.module not in seen_modules:
            seen_modules.add(unit.module)
            push(by_module.get(unit.module, ()))
    return list(reached.values())
