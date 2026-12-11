"""OpenFIGI-Zugriff mit zentralem Dateicache und begrenzter Abrufrate."""
from collections import deque
import json
import os
from pathlib import Path
import re
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MAX_BYTES = 2 * 1024 * 1024


class OpenFigiService:
    def __init__(self, root, fetcher=None, clock=time.time):
        self.root = Path(root)
        self.fetcher = fetcher or self._fetch
        self.clock = clock
        self.lock = Lock()
        self.requests = deque()

    @staticmethod
    def _fetch(jobs):
        headers = {"Content-Type": "application/json", "User-Agent": "Portman-Dataserver"}
        key = os.environ.get("OPENFIGI_API_KEY")
        if key:
            headers["X-OPENFIGI-APIKEY"] = key
        request = Request("https://api.openfigi.com/v3/mapping", data=json.dumps(jobs).encode(), headers=headers, method="POST")
        try:
            with urlopen(request, timeout=10) as response:
                raw = response.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    return 502, None
                return response.status, json.loads(raw)
        except HTTPError as error:
            return error.code, None
        except (URLError, OSError, ValueError):
            return 502, None

    def mapping(self, jobs):
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= 100:
            return 400, {"error": "1 bis 100 Kennungen erwartet."}
        for job in jobs:
            if not isinstance(job, dict) or set(job) != {"idType", "idValue"}:
                return 400, {"error": "idType und idValue erforderlich."}
            pattern = {"ID_ISIN": r"[A-Z]{2}[A-Z0-9]{9}[0-9]", "ID_WERTPAPIER": r"[A-Z0-9]{6}"}.get(job.get("idType"))
            if not pattern or not isinstance(job.get("idValue"), str) or not re.fullmatch(pattern, job["idValue"]):
                return 400, {"error": "Ungültige Kennung."}
        with self.lock:
            results = [None] * len(jobs)
            pending = {}
            for i, job in enumerate(jobs):
                key = (job["idType"], job["idValue"])
                path = self.root / ("-".join(key) + ".json")
                try:
                    stored = json.loads(path.read_text(encoding="utf-8"))
                    ttl = (30 if stored["answer"].get("data") else 7) * 86400
                    if self.clock() - stored["saved_at"] < ttl:
                        results[i] = stored["answer"]
                        continue
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                pending.setdefault(key, []).append(i)
            keys = list(pending)
            chunk_size = 100 if os.environ.get("OPENFIGI_API_KEY") else 10
            for start in range(0, len(keys), chunk_size):
                now = time.monotonic()
                while self.requests and now - self.requests[0] >= 60:
                    self.requests.popleft()
                if len(self.requests) >= (250 if os.environ.get("OPENFIGI_API_KEY") else 25):
                    return 429, {"error": "OpenFIGI-Abrufgrenze erreicht."}
                chunk = keys[start:start + chunk_size]
                self.requests.append(now)
                status, answers = self.fetcher([dict(idType=k[0], idValue=k[1]) for k in chunk])
                if status != 200 or not isinstance(answers, list) or len(answers) != len(chunk):
                    return status if status != 200 else 502, {"error": "OpenFIGI nicht erreichbar oder ungültige Antwort."}
                self.root.mkdir(parents=True, exist_ok=True)
                for key, answer in zip(chunk, answers):
                    if not isinstance(answer, dict):
                        return 502, {"error": "Ungültige OpenFIGI-Antwort."}
                    if isinstance(answer.get("data"), list) or "warning" in answer:
                        path = self.root / ("-".join(key) + ".json")
                        temporary = path.with_suffix(".tmp")
                        temporary.write_text(json.dumps({"saved_at": self.clock(), "answer": answer}), encoding="utf-8")
                        temporary.replace(path)
                    for i in pending[key]:
                        results[i] = answer
            return 200, results
