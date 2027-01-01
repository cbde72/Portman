"""Seite „Zum Server“ (V10-404): auf dem PC Vergleich und Übertragung, auf dem Server der Empfang."""
from __future__ import annotations

import json
from datetime import datetime

from flask import abort, jsonify, redirect, render_template, request, url_for

from portman_v10.application.server_sync import GROUPS, SyncDetails, SyncError, SyncItem
from portman_v10.web import transactions
from portman_v10.web.accounts import SUBTYPE_LABELS
from portman_v10.web.instruments import INSTRUMENT_TYPE_LABELS
from portman_v10.web.neu import de_number

LABELS = {"import": "Importe", "transaction": "importierte Buchungen", "depot_report": "Depotauszüge", "account": "Konten", "event": "Buchungen",
          "opening": "Eröffnungsbestände", "manual_cash_booking": "Geldbuchungen", "cash_flow_classification": "Umbuchungen",
          "cash_flow_category_rule": "Kategorieregeln", "event_category": "Kategorien", "security_delivery": "Lieferungen",
          "instrument": "Wertpapiere", "exemption_order": "Freistellungsaufträge", "document_assignment": "Belegzuordnungen"}

GROUP_TEXT = {"belege": ("Belege (PDF)", "Ohne diese Auswahl fehlen auf dem Server die PDFs neuer Buchungen."),
              "einstellungen": ("Einstellungen", "Kursmarken, Haushaltsbuch, Zinsen und Laufzeiten, Dashboard, Optimierung."),
              "kursdaten": ("Kurscache und Logos", "Kann der Server auch selbst abrufen."),
              "auswertungen": ("Vorberechnete Auswertungen", "Damit sind die Seiten auf dem Server gleich schnell; sonst rechnet er selbst.")}

# Einzelvergleich (V10-438): Überschrift je Bereich, Kürzel der Einträge und Einstellungsdateien in Worten.
AREA_TEXT = {"event": "Buchungen", "document": "Belege", "account": "Konten und Depots", "instrument": "Wertpapiere", "classification": "Umbuchungen und Einnahmen",
             "category": "Kategorien an Buchungen", "rule": "Kategorieregeln", "exemption": "Freistellungsaufträge"}
KIND_TEXT = {**transactions.KIND_LABELS, **SUBTYPE_LABELS, **INSTRUMENT_TYPE_LABELS, "DELIVERY_INBOUND": "Einlieferung", "DELIVERY_OUTBOUND": "Auslieferung",
             "DEPOT_TRANSFER": "Depotübertrag", "INTERNAL_TRANSFER": "Umbuchung", "internal_transfer": "Umbuchung", "income": "Einnahme",
             "capital_merger": "Fusion", "capital_exchange": "Umtausch", "capital_split": "Aktiensplit", "capital_spin_off": "Abspaltung",
             "RIGHTS_ALLOCATION": "Bezugsrechte", "RIGHTS_EXPIRY": "Verfall von Bezugsrechten"}
SETTING_TEXT = {"dashboard-konten.json": "Cash-Kachel im Dashboard", "haushalt.json": "Haushaltsbuch", "optimierung.json": "Portfolio-Optimierung",
                "wertpapier-angaben.json": "Angaben zu Wertpapieren", "zielschema.json": "Zielschema", "rebalancing-plan.json": "Rebalancing-Plan", "kursmarken.json": "Kursmarken",
                "ueberblick.json": "Überblick", "vermoegen-verlauf.json": "Vermögen je Monat", "analyse-einstellungen.json": "Portfolioanalyse", "online-account-assignments.json": "Konten im Onlineabruf",
                "online-balance-confirmations.json": "Bestätigte Salden im Onlineabruf"}
STATES = (("new", "Nur auf diesem PC", "kommt neu auf den Server"), ("changed", "Auf beiden, aber verschieden", "der Server bekommt die Fassung dieses PCs"),
          ("gone", "Nur auf dem Server", "entfällt dort mit der Übertragung"))


def _entry(item: SyncItem | None) -> dict | None:
    if item is None:
        return None
    amount = de_number(item.amount, min_decimals=0 if item.unit == "Stück" else 2) + f" {item.unit}" if item.amount is not None else ""
    return {"day": ".".join(reversed(item.day.split("-"))) if item.day else "", "kind": KIND_TEXT.get(item.kind, item.kind or ""), "text": item.text, "amount": amount}


def details_view(details: SyncDetails | None, locked: bool = False) -> dict | None:
    if details is None:
        return None
    areas = []
    for area in details.areas:
        groups = []
        for state, title, effect in STATES:
            count, shown = getattr(area, state), [found for found in area.differences if found.state == state]
            entries = []
            for found in shown:
                here, there = _entry(found.pc), _entry(found.server)
                entries.append({"entry": here or there or {"day": "", "kind": "", "text": "Eintrag ohne Angaben", "amount": ""},
                                "other": there if here and there and here != there else None, "same_text": state == "changed" and here == there})
            if count:
                groups.append({"title": title, "effect": "" if locked else effect, "count": count, "entries": entries, "more": count - len(shown)})
        areas.append({"key": area.key, "label": AREA_TEXT[area.key], "pc": de_number(str(area.pc)), "server": de_number(str(area.server)), "new": area.new,
                      "changed": area.changed, "gone": area.gone, "total": area.total, "groups": groups})
    return {"areas": areas, "different": [area for area in areas if area["total"]],
            "settings": [SETTING_TEXT.get(name, name) for name in details.settings], "missing_documents": details.missing_documents,
            "missing_size": f"{details.missing_bytes / 1e6:.1f}".replace(".", ",") if details.missing_bytes >= 1e5 else "unter 0,1"}


def _when(value: str | None) -> str:
    if not value:
        return "–"
    moment, _, label = value.partition(" ")
    try:
        parsed = datetime.fromisoformat(moment)
    except ValueError:
        return "–"
    return f"{parsed.astimezone():%d.%m.%Y, %H:%M}" + (f" ({label})" if label else "")


def register_server_sync(app, client, receiver, *, chrome):
    def job_view(job):
        if job is None:
            return None
        found, chosen = job.comparison, client.groups()
        details = details_view(found.details, found.server_newer) if found is not None else None
        counts = [] if found is None or details is not None else [   # sonst stehen die Anzahlen im Einzelvergleich
            ("Buchungen", found.pc.events, found.server.events), ("Belege", found.pc.documents, found.server.documents)]
        rows = [] if found is None else [
            *counts, ("Letzter Import", _when(found.pc.last_import), _when(found.server.last_import)),
            ("Letzte Änderung", _when(found.pc.last_change), _when(found.server.last_change)),
            ("Rechencode", *(("gleich", "gleich") if found.same_code else (found.pc.commit, found.server.commit)))]
        percent = min(100, job.done_bytes * 100 // job.total_bytes) if job.total_bytes else None
        return {"id": job.id, "address": job.address, "phase": job.phase, "text": job.text, "running": job.running, "rows": rows,
                "foreign": [(LABELS.get(kind, "weitere Änderungen"), count) for kind, count in found.foreign] if found else [],
                "groups": [(key, *GROUP_TEXT[key], f"{size / 1e6:.0f}" if size >= 5e5 else "unter 1", key in chosen, key == "einstellungen" and found.settings_newer)
                           for key, size in found.sizes if key != "auswertungen" or found.same_code] if found else [],
                "details": details, "server_newer": found is not None and found.server_newer,
                "server_settings": [SETTING_TEXT.get(name, name) for name in found.server_settings or ()] if found else [], "last_transfer": _when(found.last_transfer) if found and found.last_transfer else None,
                "verified": job.verified, "percent": percent, "size": f"{job.total_bytes / 1e6:.0f}" if job.total_bytes else None,
                "same_program": found is None or found.same_code}

    def page(error: str | None = None, status: int = 200, address: str | None = None, entered: str | None = None):
        saved = client.settings() if client is not None else {"adresse": "", "zertifikat": ""}
        return render_template("neu/server_abgleich.html", active="neu_server_sync_page", sending=client is not None, receiving=receiver is not None,
                               address=address if address is not None else saved["adresse"], certificate=saved["zertifikat"] if entered is None else entered,
                               can_remember=client is not None and client.can_remember, remembered=client is not None and client.remembers_password(),
                               job=job_view(client.job()) if client is not None else None, error=error, **chrome()), status

    @app.get("/neu/server-abgleich")
    def neu_server_sync_page():
        return page()

    @app.get("/neu/server-abgleich/lauf")
    def neu_server_sync_progress():
        if client is None:
            abort(404)
        if request.headers.get("HX-Request") != "true":
            return redirect(url_for("neu_server_sync_page"))
        return render_template("neu/_server_abgleich_lauf.html", job=job_view(client.job()), csrf_token=chrome()["csrf_token"])

    @app.post("/neu/server-abgleich/vergleich")
    def neu_server_sync_compare():
        if client is None:
            abort(404)
        try:
            client.compare(request.form.get("adresse", ""), request.form.get("kennwort", ""), request.form.get("zertifikat", ""),
                           request.form.get("merken") == "1")
        except SyncError as failure:
            return page(str(failure), 400, request.form.get("adresse", ""), request.form.get("zertifikat", ""))
        return redirect(url_for("neu_server_sync_page") + "#abgleich-lauf", code=303)

    @app.post("/neu/server-abgleich/uebertragen")
    def neu_server_sync_transfer():
        if client is None:
            abort(404)
        try:
            client.transfer(request.form.get("vorgang", ""), [name for name in GROUPS if name in request.form.getlist("teil")])
        except SyncError as failure:
            return page(str(failure), 400)
        return redirect(url_for("neu_server_sync_page") + "#abgleich-lauf", code=303)

    # Empfang (nur auf dem Server) ------------------------------------------------------------------------------------
    def answered(work):
        if receiver is None:
            abort(404)
        try:
            return jsonify(work() or {})
        except SyncError as failure:
            return jsonify(fehler=str(failure)), 409
        except (ValueError, TypeError, OSError):
            app.logger.exception("Empfang des Server-Abgleichs fehlgeschlagen")
            return jsonify(fehler="Der Server konnte die Daten nicht annehmen."), 500

    def uploaded() -> bytes:
        file = request.files.get("daten")
        return file.read() if file is not None else b""

    @app.get("/neu/server-abgleich/empfang/status")
    def neu_server_sync_status():
        return answered(lambda: receiver.status() | {"csrf_token": chrome()["csrf_token"]})

    @app.get("/neu/server-abgleich/empfang/fortschritt")
    def neu_server_sync_state():
        return answered(lambda: receiver.progress() | {"csrf_token": chrome()["csrf_token"]})

    @app.post("/neu/server-abgleich/empfang/beginn")
    def neu_server_sync_begin():
        return answered(lambda: receiver.begin(json.loads(uploaded()), request.form.get("stand", ""),
                                               json.loads(request.form.get("auswahl", "null"))))

    @app.post("/neu/server-abgleich/empfang/einzelheiten")
    def neu_server_sync_items():
        return answered(lambda: receiver.items(json.loads(uploaded())))

    @app.post("/neu/server-abgleich/empfang/teil")
    def neu_server_sync_part():
        return answered(lambda: receiver.receive(request.form.get("id", ""), json.loads(request.form.get("teile", "")), uploaded()))

    @app.post("/neu/server-abgleich/empfang/abschluss")
    def neu_server_sync_finish():
        return answered(lambda: receiver.finish(request.form.get("id", "")))
