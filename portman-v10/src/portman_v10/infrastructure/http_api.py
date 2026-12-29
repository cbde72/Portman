"""Versionierte JSON-HTTP-Transporthülle für den Anwendungsvertrag.

Der Adapter stellt nur die Funktionen von ``ApplicationService`` bereit. Er
enthält keine Buchungsregeln und kann als WSGI-Anwendung ausschließlich an
Loopback gebunden werden.
"""
from __future__ import annotations

import base64
import ipaddress
import inspect
import json
from dataclasses import fields, is_dataclass
from datetime import date
from enum import StrEnum
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints
from wsgiref.simple_server import WSGIServer, make_server

from portman_v10.application.contracts import ApplicationError, ApplicationService, ErrorCode


API_VERSION = "1"
_METHODS = frozenset(name for name in ApplicationService.__dict__ if not name.startswith("_") and callable(getattr(ApplicationService, name, None)))


def _encode(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, bytes):
        return {"encoding": "base64", "data": base64.b64encode(value).decode("ascii")}
    if is_dataclass(value):
        return {field.name: _encode(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_encode(item) for item in value]
    return value


def _decode(value: Any, expected: Any, request_id: str | None = None) -> Any:
    origin = get_origin(expected)
    args = get_args(expected)
    if expected is Any:
        return value
    if origin in (Union, UnionType):
        if type(None) in args and value is None:
            return None
        for option in args:
            if option is not type(None):
                try:
                    return _decode(value, option, request_id)
                except (TypeError, ValueError, KeyError):
                    continue
        raise ValueError("Wert passt zu keinem erlaubten Typ")
    if expected is date:
        if not isinstance(value, str):
            raise ValueError("Datum muss als ISO-Text übertragen werden")
        return date.fromisoformat(value)
    if expected is bytes:
        if not isinstance(value, dict) or value.get("encoding") != "base64":
            raise ValueError("Binärdaten müssen Base64-kodiert sein")
        return base64.b64decode(value["data"], validate=True)
    if isinstance(expected, type) and issubclass(expected, StrEnum):
        return expected(value)
    if isinstance(expected, type) and is_dataclass(expected):
        if not isinstance(value, dict):
            raise ValueError(f"{expected.__name__} muss als JSON-Objekt übertragen werden")
        hints = get_type_hints(expected)
        known = {field.name for field in fields(expected)}
        if set(value) - known:
            raise ValueError(f"Unbekannte Felder für {expected.__name__}")
        supplied = dict(value)
        if "request_id" in known and request_id is not None:
            if "request_id" in supplied and supplied["request_id"] != request_id:
                raise ValueError("request_id im Umschlag und Befehl widersprechen sich")
            supplied.setdefault("request_id", request_id)
        return expected(**{key: _decode(item, hints[key], request_id) for key, item in supplied.items()})
    if origin is tuple:
        if not isinstance(value, list):
            raise ValueError("Tupelwert muss als JSON-Liste übertragen werden")
        item_type = args[0] if len(args) == 2 and args[1] is Ellipsis else None
        return tuple(_decode(item, item_type, request_id) if item_type else item for item in value)
    if origin is tuple:
        if not isinstance(value, list):
            raise ValueError("Tupelwert muss als JSON-Liste übertragen werden")
        item_type = args[0] if len(args) == 2 and args[1] is Ellipsis else None
        return tuple(_decode(item, item_type) if item_type else item for item in value)
    if origin is not None and str(origin).endswith("Literal"):
        if value not in args:
            raise ValueError("Wert liegt außerhalb der erlaubten Auswahl")
        return value
    if expected in (str, int, bool, float):
        if type(value) is not expected:
            raise ValueError(f"Wert muss vom Typ {expected.__name__} sein")
    return value


def create_json_api(service: ApplicationService):
    """Erzeugt eine kleine WSGI-API; der Aufrufer muss sie an Loopback binden."""

    def respond(start_response, status: str, body: dict[str, Any]):
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        start_response(status, [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(payload))), ("Cache-Control", "no-store")])
        return [payload]

    def app(environ, start_response):
        if environ.get("REQUEST_METHOD") != "POST":
            return respond(start_response, "405 Method Not Allowed", {"api_version": API_VERSION, "error": {"code": "METHOD_NOT_ALLOWED", "message": "Nur POST wird unterstützt"}})
        route = environ.get("PATH_INFO", "").strip("/").split("/")
        if len(route) != 3 or route[:2] != ["api", f"v{API_VERSION}"]:
            return respond(start_response, "404 Not Found", {"api_version": API_VERSION, "error": {"code": "NOT_FOUND", "message": "API-Endpunkt nicht gefunden"}})
        method_name = route[2]
        if method_name not in _METHODS:
            return respond(start_response, "404 Not Found", {"api_version": API_VERSION, "error": {"code": "NOT_FOUND", "message": "Anwendungsfunktion nicht gefunden"}})
        try:
            length = int(environ.get("CONTENT_LENGTH") or "0")
            if length < 0 or length > 16 * 1024 * 1024:
                raise ValueError("Anfrage überschreitet die erlaubte Größe")
            raw = environ["wsgi.input"].read(length)
            request = json.loads(raw or b"{}")
            if not isinstance(request, dict) or request.get("api_version") != API_VERSION or not isinstance(request.get("arguments", {}), dict):
                raise ValueError("API-Version oder arguments sind ungültig")
            arguments = request.get("arguments", {})
            request_id = request.get("request_id")
            if request_id is not None and (not isinstance(request_id, str) or not request_id.strip()):
                raise ValueError("request_id muss ein nichtleerer Text sein")
            hints = get_type_hints(getattr(ApplicationService, method_name))
            decoded = {key: _decode(value, hints.get(key, Any), request_id) for key, value in arguments.items()}
            for name, parameter in inspect.signature(getattr(service, method_name)).parameters.items():
                if name not in decoded and parameter.default is not inspect.Parameter.empty:
                    decoded[name] = parameter.default
            if request_id is not None and "request_id" in hints:
                if "request_id" in decoded and decoded["request_id"] != request_id:
                    raise ValueError("request_id im Umschlag und Argument widersprechen sich")
                decoded.setdefault("request_id", request_id)
            result = getattr(service, method_name)(**decoded)
            return respond(start_response, "200 OK", {"api_version": API_VERSION, "result": _encode(result)})
        except ApplicationError as exc:
            code = exc.code.value
            status = "404 Not Found" if exc.code is ErrorCode.NOT_FOUND else "409 Conflict" if exc.code in {ErrorCode.STALE_REVISION, ErrorCode.REQUEST_ID_REUSED, ErrorCode.POSSIBLE_DUPLICATE, ErrorCode.SOURCE_CONFLICT, ErrorCode.DEPENDENCY_CONFLICT} else "422 Unprocessable Content"
            return respond(start_response, status, {"api_version": API_VERSION, "error": {"code": code, "message": exc.message}})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            return respond(start_response, "400 Bad Request", {"api_version": API_VERSION, "error": {"code": ErrorCode.VALIDATION_ERROR.value, "message": str(exc)}})
        except Exception:
            return respond(start_response, "500 Internal Server Error", {"api_version": API_VERSION, "error": {"code": ErrorCode.STORAGE_ERROR.value, "message": "Interner Anwendungsfehler"}})

    return app


def make_loopback_server(service: ApplicationService, host: str = "127.0.0.1", port: int = 8766) -> WSGIServer:
    """Erzeugt einen WSGI-Server, der ausschließlich an einer Loopback-IP lauscht."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise ValueError("Host muss eine konkrete Loopback-IP-Adresse sein") from exc
    if not address.is_loopback:
        raise ValueError("Die JSON-API darf bis zur Anmeldung nur an Loopback lauschen")
    return make_server(host, port, create_json_api(service))
