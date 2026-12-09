"""Persistente Statuslogs und optionale Gotify-Benachrichtigungen."""

from __future__ import annotations

import json
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
LOGGER = logging.getLogger("portman")


def configure_logging() -> logging.Logger:
    log_dir = Path(os.environ.get("PORTMAN_LOG_DIR", ROOT / "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(formatter)
    file_handler = RotatingFileHandler(
        log_dir / "portman-dataserver.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    LOGGER.setLevel(logging.INFO)
    LOGGER.handlers.clear()
    LOGGER.addHandler(stream)
    LOGGER.addHandler(file_handler)
    LOGGER.propagate = False
    return LOGGER


def send_gotify(title: str, message: str, priority: int = 4) -> bool:
    token = os.environ.get("GOTIFY_APP_TOKEN", "").strip()
    if not token:
        return False
    base_url = os.environ.get("GOTIFY_URL", "").strip().rstrip("/")
    if not base_url:  # Adresse nur aus .env (GOTIFY_URL), keine Heimnetz-Adresse im Code
        return False
    endpoint = base_url if base_url.endswith("/message") else f"{base_url}/message"
    body = json.dumps({"title": title, "message": message, "priority": priority}).encode("utf-8")
    request = Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json", "X-Gotify-Key": token},
        method="POST",
    )
    try:
        with urlopen(request, timeout=4) as response:
            return 200 <= response.status < 300
    except HTTPError as error:
        LOGGER.warning("Gotify-Versand fehlgeschlagen (HTTP %s).", error.code)
    except (TimeoutError, URLError, OSError) as error:
        LOGGER.warning("Gotify ist nicht erreichbar (%s).", type(error).__name__)
    return False


def status(level: int, message: str, *, notify_title: str | None = None, priority: int = 4) -> None:
    LOGGER.log(level, message)
    if notify_title and send_gotify(notify_title, message, priority):
        LOGGER.info("Gotify-Meldung gesendet: %s", notify_title)
