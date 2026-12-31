"""Online-Anwendungsfälle; Weboberflächen greifen nur auf diese Workflow-Methoden zu."""
import base64
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
import json
import os
import re
from uuid import uuid4

from portman_v10.application.contracts import ApplicationError, CommitImport, ConflictDecision, DocumentUpload, ImportStart
from portman_v10.application.online_banking import IDENTIFIER_CONTEXTS, PROVIDERS, OnlineBankingError, credential_fields
from .file_credentials import FileBankCredentialStore
from .online_jobs import DEFAULT_HISTORY_DAYS, OnlineBankingJobs, source_key
from .windows_credentials import WindowsBankCredentialStore, CredentialStoreError
from portman_v10.infrastructure.pending_purchases import expected_debit


# V10-353: Tage vor dem Ausgangstag für nachgereichte Buchungen; Dubletten überspringt der Import.
HISTORY_OVERLAP_DAYS = 5
HISTORY_LIMIT_DAYS = 400


def _german_day(day):
    return day.strftime("%d.%m.%Y")


def _german_amount(value, currency):
    text = f"{Decimal(value):,.2f}".replace(",", " ").replace(".", ",").replace(" ", ".")
    return text + " " + ("€" if currency == "EUR" else currency)


class OnlineServiceMixin:
    def _online_runtime(self):
        with self._lock:
            if not hasattr(self,'_online_jobs'):
                self._online_jobs = OnlineBankingJobs()
                self._online_credentials = (WindowsBankCredentialStore if os.name == "nt" else FileBankCredentialStore)(self.storage.root)
                self._online_credential_versions = {}
            return self._online_jobs,self._online_credentials

    def online_credentials_status(self):
        _,store = self._online_runtime()
        try:
            return {'available':store.available,'windows':store.can_reveal,'providers':{provider:store.has(provider) for provider in PROVIDERS}}
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def reveal_online_credentials(self, provider):
        _,store = self._online_runtime()
        if not store.can_reveal:
            raise OnlineBankingError("Gespeicherte Zugangsdaten werden auf dem Server nicht angezeigt. Zum Ändern bitte neu eingeben.")
        return self._stored_online_credentials(provider)

    def _stored_online_credentials(self, provider):
        try:
            return self._online_runtime()[1].load(provider)
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def delete_online_credentials(self, provider):
        _,store = self._online_runtime()
        try:
            with self._lock:
                store.delete(provider)
                self._online_credential_versions[provider] = self._online_credential_versions.get(provider, 0) + 1
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def _resolve_online_credentials(self, provider, values, store):
        if provider not in PROVIDERS:
            raise OnlineBankingError("Bitte eine einzelne Bank auswählen.")
        fields = credential_fields(provider)
        prefix = "comdirect_" if provider == "comdirect" else "fints_"
        entered = {key: values.get(prefix + key if key in {"username", "pin"} else key, "") for key in fields}
        entered = {key: value.strip() if key in {"username", "product_id", "client_id", "tan_medium"} else value
                   for key, value in entered.items() if isinstance(value, str) and value.strip()}
        # Vollständig eingegebene Zugangsdaten funktionieren auch bei einem beschädigten alten Eintrag.
        stored = store.load(provider) if store.available and len(entered) != len(fields) else {}
        for identifier, secret in (("username", "pin"), ("client_id", "client_secret")):
            if identifier in entered and stored.get(identifier) != entered[identifier] and secret not in entered:
                raise OnlineBankingError("Bitte zum geänderten Benutzernamen oder zur Client-ID auch das zugehörige Passwort eingeben.")
        resolved = {key: entered.get(key, stored.get(key, "")) for key in fields}
        if not all(resolved.values()):
            raise OnlineBankingError("Bitte alle Zugangsdaten für die ausgewählte Bank vollständig eingeben.")
        return resolved

    def online_credential_metadata(self, provider):
        values = self._stored_online_credentials(provider)
        return {key: values[key] for key in ("username", "product_id", "client_id", "tan_medium") if key in values} | {
            "stored": bool(values), "pin_saved": bool(values.get("pin")), "secret_saved": bool(values.get("client_secret"))}

    def save_online_credentials(self, provider, values):
        _, store = self._online_runtime()
        try:
            resolved = self._resolve_online_credentials(provider, values, store)
            with self._lock:
                store.save(provider, resolved)
                self._online_credential_versions[provider] = self._online_credential_versions.get(provider, 0) + 1
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None
        return self.online_credential_metadata(provider)

    def start_online_fetch(self, owner, values):
        jobs, store = self._online_runtime()
        values = dict(values)
        provider = values.get("provider", "")
        try:
            if provider == "all":
                values["_connections"] = [(bank, store.load(bank)) for bank in PROVIDERS if store.has(bank)]
            elif provider in PROVIDERS:
                resolved = self._resolve_online_credentials(provider, values, store)
                values.update(resolved)
            else:
                raise OnlineBankingError("Bitte eine unterstützte Bank auswählen.")
            if values.get("history_auto") == "1":
                values["_history_starts"] = {row["key"]: row["start"] for row in self._online_history_rows()}
            known = self._known_online_documents("comdirect")
            values["_known_documents"] = known
            values["_connections"] = [(bank, {**entry, "_known_documents": known}) for bank, entry in values.get("_connections", ())]
            on_success = None
            if provider in PROVIDERS and values.get("remember_credentials") == "1":
                with self._lock:
                    version = self._online_credential_versions.get(provider, 0)
                def save_after_success(bank, credentials):
                    with self._lock:
                        if bank != provider or self._online_credential_versions.get(bank, 0) != version:
                            return
                        try:
                            store.save(bank, {key: credentials[key] for key in credential_fields(bank)})
                            self._online_credential_versions[bank] = version + 1
                        except CredentialStoreError:
                            raise OnlineBankingError("Abruf erfolgreich, aber Zugangsdaten konnten nicht gespeichert werden.") from None
                on_success = save_after_success
            return jobs.start(owner, values, on_success=on_success)
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None
        finally:
            values.clear()

    @staticmethod
    def _normalized_iban(value):
        return re.sub(r"\s+", "", str(value or "")).upper()

    @staticmethod
    def _normalized_number(value):
        return re.sub(r"[\s./-]+", "", str(value or "")).upper()

    def _online_accounts(self):
        accounts, cursor = {}, None
        while True:
            page = self.list_accounts(cursor=cursor, limit=100)
            accounts.update((account.account_id, account) for account in page.items if account.active)
            cursor = page.next_cursor
            if not cursor:
                return accounts

    def _online_history_rows(self):
        """Startdatum je zugeordnetem Geldkonto: ab dem letzten Tag mit stimmendem Saldo, sonst ab der letzten Buchung."""
        today = date.today()
        earliest = today - timedelta(days=HISTORY_LIMIT_DAYS)
        accounts, confirmed, rows = self._online_accounts(), self._online_confirmations(), []
        for key, account_id in self._online_bindings().items():
            account = accounts.get(account_id)
            if account is None or account.kind != "cash" or not account.currency:
                continue
            verified, last = self.store.online_cash_anchor(
                account_id, account.currency, confirmed.get(account_id, ()), since=earliest, until=today)
            if verified:
                start, reason = verified, f"Saldo am {_german_day(verified)} bestätigt"
            elif last:
                start, reason = last, f"letzter belegter Umsatz {_german_day(last)}, kein bestätigter Saldo"
            else:
                start, reason = today - timedelta(days=DEFAULT_HISTORY_DAYS), "noch keine Buchungen"
            start = max(earliest, start - timedelta(days=HISTORY_OVERLAP_DAYS if verified or last else 0))
            rows.append({"key": key, "account": account.name, "start": start, "reason": reason})
        return sorted(rows, key=lambda row: row["account"].casefold())

    def online_history_plan(self):
        return [{"account": row["account"], "start": row["start"].isoformat(), "reason": row["reason"]}
                for row in self._online_history_rows()]

    def _online_balance_checks(self, sources, accounts, *, imported):
        """Vergleicht den gemeldeten Banksaldo mit dem V10-Saldo desselben Tages; bucht nie eine Korrektur."""
        checks = []
        for source in sources:
            account = accounts.get(source.get("account_id") or "")
            if account is None or account.kind != "cash" or not account.currency or source.get("bank_balance") is None:
                continue
            day = date.fromisoformat(source["balance_date"])
            booked = self.store.online_cash_balance(account.account_id, account.currency, day)
            bank = Decimal(source["bank_balance"])
            check = {"account_id": account.account_id, "account": account.name, "date": day.isoformat(), "day": _german_day(day),
                     "bank_value": source["bank_balance"], "bank": _german_amount(bank, account.currency),
                     "portman": None, "difference": None, "state": "unknown",
                     "message": "V10-Saldo unvollständig oder nicht vorhanden; kein Vergleich möglich."}
            if booked is not None:
                difference = Decimal(booked) - bank
                check.update(portman=_german_amount(booked, account.currency),
                             difference=_german_amount(difference, account.currency))
                if difference == 0:
                    check.update(state="ok", message="Saldo stimmt überein.")
                elif not imported:
                    check.update(state="pending", message="Umsätze dieses Abrufs sind noch nicht übernommen.")
                elif (debits := [item for item in self.store.announced_purchase_debits(account.account_id, account.currency, day)
                                 if expected_debit(item, day)]) and difference == -sum(Decimal(item.amount.text) for item in debits):
                    # V10-476: Die Bank zieht die Käufe schon vom Saldo ab, liefert sie aber noch nicht als Umsatz.
                    count = "einen angekündigten Kauf" if len(debits) == 1 else f"{len(debits)} angekündigte Käufe"
                    check.update(state="explained", message=f"Erklärt durch {count}: Die Abrechnung liegt vor, der Umsatz der Bank fehlt noch.")
                else:
                    today = date.today()
                    verified, _last = self.store.online_cash_anchor(
                        account.account_id, account.currency, self._online_confirmations().get(account.account_id, ()),
                        since=today - timedelta(days=HISTORY_LIMIT_DAYS), until=day)
                    hint = (f"Zuletzt bestätigter Saldo: {_german_day(verified)}. Umsätze ab dann prüfen."
                            if verified else "In den letzten 400 Tagen gibt es keinen bestätigten Saldo; Umsätze und Auszüge prüfen.")
                    # V10-478: Bleibt der angekündigte Umsatz aus, fehlt eine Buchung; die Abrechnung ist dann nur der Hinweis.
                    late = [item for item in self.store.announced_purchase_debits(account.account_id, account.currency, day)
                            if not expected_debit(item, day)]
                    if late:
                        hint = (f"{'Zu einer älteren Kaufabrechnung' if len(late) == 1 else f'Zu {len(late)} älteren Kaufabrechnungen'} fehlt der Umsatz der Bank "
                                f"(erwartet ab {_german_day(min(item.debit_date or item.trade_date for item in late))}). ") + hint
                    check.update(state="different", message=hint)
            checks.append(check)
        return checks

    def confirm_online_balances(self, owner, identity):
        """Nach der Übernahme: stimmende Salden als Ausgangstag merken, Abweichungen als Warntexte liefern."""
        result = self.online_status(owner, identity).get("result") or {}
        checks = result.get("balance_checks", [])
        doubtful = self.store.count_doubtful_purchases()
        matching = [check for check in checks if check["state"] == "ok"]
        if matching:
            try:
                self._online_confirmations(matching)
            except OnlineBankingError:
                pass  # Der Import ist bereits gebucht; ohne Vermerk gilt weiter der ältere Ausgangstag.
        warnings = [f"{'Ein Kauf wurde' if doubtful == 1 else f'{doubtful} Käufe wurden'} möglicherweise storniert: Es gibt eine Gutschrift in gleicher "
                    "Höhe, die Stücke sind aber durch einen Beleg gebucht. Hinweis an der Kaufbuchung beachten."] if doubtful else []
        return warnings + [f"Saldo weicht ab: {check['account']} am {_german_day(date.fromisoformat(check['date']))} – Bank {check['bank']}, "
                f"V10 {check['portman']}, Differenz {check['difference']}. {check['message']}"
                for check in checks if check["state"] == "different"]

    @staticmethod
    def _online_number_kind(source):
        if source["provider"] == "milesandmore":
            return "card_number"
        return "depot_number" if source.get("kind") == "position" else "account_number"

    def _online_known_numbers(self, source, account):
        """Hinterlegte Nummern dieser Bank; bei Karten nur die letzten vier Ziffern, mehr gibt der Abruf nicht weiter."""
        context, kind = IDENTIFIER_CONTEXTS.get(source["provider"], ""), self._online_number_kind(source)
        numbers = {self._normalized_number(identifier.value) for identifier in account.identifiers
                   if identifier.identifier_type.casefold() == kind and identifier.context.casefold() == context}
        return {number[-4:] for number in numbers} if kind == "card_number" else numbers

    def _online_target_compatible(self, source, account):
        if source.get("identity_conflict") or not account or (source.get("kind") and account.kind != source["kind"]):
            return False
        if account.kind == "position" and account.subtype != "depot":
            return False
        if account.kind == "cash" and source.get("currency") and account.currency != source["currency"]:
            return False
        iban = self._normalized_iban(source.get("iban"))
        known_ibans = {self._normalized_iban(identifier.value) for identifier in account.identifiers
                       if identifier.identifier_type.casefold() == "iban"}
        if account.kind == "cash" and iban and known_ibans:
            return iban in known_ibans
        number = self._normalized_number(source.get("number"))
        if number:
            number += self._normalized_number(source.get("subaccount"))
            known_numbers = self._online_known_numbers(source, account)
            if source["provider"] == "fnz" and any(min(len(known), len(number)) > 6 and (known.startswith(number) or number.startswith(known))
                                                   for known in known_numbers):
                return True  # Portal und Belege nennen die Nummer mit oder ohne Unterdepot; automatisch zählt nur Gleichheit
            if known_numbers and number not in known_numbers:
                return False
        return True

    def _online_identifier_targets(self, source, accounts):
        compatible = [account for account in accounts.values() if self._online_target_compatible(source, account)]
        iban = self._normalized_iban(source.get("iban"))
        if source.get("kind") == "cash" and iban:
            matches = [account.account_id for account in compatible
                       if any(identifier.identifier_type.casefold() == "iban"
                              and self._normalized_iban(identifier.value) == iban for identifier in account.identifiers)]
            if matches:
                return matches, "IBAN"
        number = self._normalized_number(source.get("number"))
        subaccount = self._normalized_number(source.get("subaccount"))
        if not number or source.get("kind") not in {"position", "cash"}:
            return [], ""
        number += subaccount
        matches = [account.account_id for account in compatible if number in self._online_known_numbers(source, account)]
        return matches, {"depot_number": "Depotnummer", "card_number": "der letzten vier Ziffern der Kartennummer"}.get(
            self._online_number_kind(source), "Kontonummer")

    def online_status(self, owner, identity, *, page=1, query=""):
        status = self._online_runtime()[0].status(owner, identity, page=page, query=query)
        if status["result"]:
            bindings = self._online_bindings()
            accounts = self._online_accounts()
            sources = status["result"].get("sources", [])
            for source in sources:
                saved = bindings.get(source["key"], "")
                matches, criterion = self._online_identifier_targets(source, accounts)
                source["eligible_account_ids"] = [account.account_id for account in accounts.values()
                                                   if self._online_target_compatible(source, account)]
                source["account_id"] = ""
                source["assignment_reason"] = "Bitte Konto oder Depot auswählen"
                if source.get("identity_conflict"):
                    source["assignment_reason"] = "Widersprüchliche Kontokennung in der Bankantwort"
                elif source["key"] in bindings and not saved:
                    source["assignment_reason"] = "Gespeichert: nicht übernehmen"
                elif saved and self._online_target_compatible(source, accounts.get(saved)) and (not matches or saved in matches):
                    source["account_id"] = saved
                    source["assignment_reason"] = "Gespeicherte Zuordnung"
                elif len(matches) == 1:
                    source["account_id"] = matches[0]
                    source["assignment_reason"] = "Eindeutig anhand " + criterion
                elif matches:
                    source["assignment_reason"] = criterion + " mehrdeutig – bitte prüfen"
                elif saved:
                    source["assignment_reason"] = "Gespeicherte Zuordnung stimmt nicht mehr – bitte prüfen"
            # Zwei Abrufquellen dürfen nie still demselben Portman-Konto zugeordnet werden.
            for source in sources:
                target = source["account_id"]
                if target and sum(other["account_id"] == target for other in sources) > 1:
                    for other in sources:
                        if other["account_id"] == target:
                            other["account_id"] = ""
                            other["assignment_reason"] = "Mehrere Bankquellen passen auf dieses Konto – bitte prüfen"
            status["result"]["balance_checks"] = self._online_balance_checks(
                sources, accounts, imported=bool(status.get("import_job")))
        return status

    def _online_confirmations(self, matching=None):
        """Bestätigte Banksalden je Konto (höchstens zwölf), gespeichert neben den Kontozuordnungen im Profil."""
        path = self.storage.root / "online-balance-confirmations.json"
        with self._lock:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                values = {account_id: tuple((date.fromisoformat(day), str(Decimal(value))) for day, value in rows)
                          for account_id, rows in raw.items()}
            except (OSError, ValueError, TypeError, AttributeError, ArithmeticError):
                # Nur eine Abkürzung für das Startdatum: ohne lesbare Datei gelten die Kontoauszüge.
                values = {}
            if matching:
                for check in matching:
                    rows = dict(values.get(check["account_id"], ()))
                    rows[date.fromisoformat(check["date"])] = check["bank_value"]
                    values[check["account_id"]] = tuple(sorted(rows.items())[-12:])
                self._write_online_json(path, {account_id: [[day.isoformat(), value] for day, value in rows]
                                               for account_id, rows in values.items()},
                                        "Bestätigte Salden konnten nicht sicher gespeichert werden.")
            return values

    def _online_documents(self, additions=None):
        """V10-481: Bankkennung → Belegkennung je Bank, damit übernommene PDFs nicht erneut geladen werden."""
        path = self.storage.root / "online-documents.json"
        with self._lock:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                values = {bank: {str(key): str(value) for key, value in rows.items()} for bank, rows in raw.items()}
            except (OSError, ValueError, TypeError, AttributeError):
                values = {}  # nur eine Abkürzung: ohne lesbare Datei wird erneut geladen
            if additions:
                for bank, rows in additions.items():
                    values.setdefault(bank, {}).update(rows)
                try:
                    self._write_online_json(path, values, "Belegkennungen konnten nicht gespeichert werden.")
                except OnlineBankingError:
                    pass  # Die Belege selbst sind abgelegt; der nächste Abruf lädt sie nur noch einmal.
            return values

    def _known_online_documents(self, bank):
        """Kennungen der Belege, die übernommen sind oder zur Prüfung bereitliegen; nach einer Rücknahme wird neu geladen."""
        rows = self._online_documents().get(bank, {})
        stored = {row[0] for row in self.store.previous_imports_for_documents(tuple(rows.values()))}
        return tuple(sorted(key for key, document_id in rows.items() if document_id in stored))

    @staticmethod
    def _write_online_json(path, values, message):
        temporary = path.with_name("." + path.stem + "-" + uuid4().hex + ".tmp")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(values, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        except OSError:
            raise OnlineBankingError(message) from None
        finally:
            temporary.unlink(missing_ok=True)

    def _online_bindings(self, assignments=None):
        path = self.storage.root / "online-account-assignments.json"
        with self._lock:
            try:
                values = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(values, dict) or not all(isinstance(key, str) and isinstance(value, str)
                                                          for key, value in values.items()):
                    raise ValueError
            except FileNotFoundError:
                values = {}
            except (OSError, ValueError):
                raise OnlineBankingError("Gespeicherte Kontozuordnungen konnten nicht gelesen werden.") from None
            if assignments is not None:
                # Ein ausdrücklich abgewähltes Konto soll auch beim nächsten Abruf abgewählt bleiben.
                values.update(assignments)
                self._write_online_json(path, values, "Kontozuordnungen konnten nicht sicher gespeichert werden.")
            return values

    def _validate_online_assignments(self, owner, identity, assignments):
        status = self._online_runtime()[0].status(owner, identity)
        sources = {source["key"]: source for source in (status.get("result") or {}).get("sources", [])}
        accounts = self._online_accounts()
        seen = set()
        for key, target in assignments.items():
            if key not in sources:
                raise OnlineBankingError("Unbekannte Bankquelle.")
            if not target:
                continue
            if target in seen:
                raise OnlineBankingError("Mehrere Bankquellen dürfen nicht demselben V10-Konto zugeordnet werden.")
            if not self._online_target_compatible(sources[key], accounts.get(target)):
                raise OnlineBankingError("Zielkonto, IBAN oder Kontotyp passt nicht zur Bankquelle.")
            seen.add(target)

    def save_online_assignments(self, owner, identity, assignments):
        self._validate_online_assignments(owner, identity, assignments)
        self._online_bindings(assignments)

    def migrate_online_credentials(self, legacy_directory=None):
        _,store = self._online_runtime()
        copied = 0
        try:
            for provider in PROVIDERS:
                if store.has(provider):
                    continue
                values = store.load_v09(provider,legacy_directory) if legacy_directory else WindowsBankCredentialStore().load(provider)
                if values:
                    with self._lock:
                        store.save(provider,values)
                        self._online_credential_versions[provider] = self._online_credential_versions.get(provider, 0) + 1
                    copied += 1
            return copied
        except CredentialStoreError as error:
            raise OnlineBankingError(str(error)) from None

    def submit_online_tan(self, owner, identity, tan):
        return self._online_runtime()[0].submit_tan(owner,identity,tan)

    def cancel_online_fetch(self, owner, identity):
        return self._online_runtime()[0].cancel(owner,identity)

    def get_online_document(self, owner, identity, document_id):
        for provider,batch in self._online_runtime()[0].batches(owner,identity):
            for document in batch.documents:
                if source_key(provider,document.external_id+document.account) == document_id:
                    content = base64.b64decode(document.content_b64,validate=True)
                    if not content.startswith(b'%PDF-') or b'%%EOF' not in content[-4096:]:
                        raise OnlineBankingError('Das gelieferte Dokument ist kein vollständiges PDF.')
                    return document.title,content
        raise OnlineBankingError('Dokument nicht gefunden oder Abruf abgelaufen.')

    def start_online_import(self, owner, identity, assignments, *, include_documents=False):
        jobs,_ = self._online_runtime()
        # Derselbe Abruf kann nicht durch Doppelklick zwei Vorschauen anlegen.
        with self._lock, jobs._condition:
            job = jobs._owned(owner,identity)
            if job['import_job']:
                return self.get_job(job['import_job'])
            self._validate_online_assignments(owner, identity, assignments)
            entries = jobs.batches(owner,identity)
            documents, known, loaded = [], False, {}
            targets = {}
            for provider,batch in entries:
                if batch.errors:
                    continue
                for source in batch.account_names:
                    key = source_key(provider,source)
                    target = assignments.get(key)
                    if not target:
                        continue
                    if target in targets and targets[target] != key:
                        raise OnlineBankingError('Mehrere Bankkonten dürfen nicht demselben V10-Konto zugeordnet werden.')
                    targets[target] = key
                    account = self.get_account(target)
                    if not account.active:
                        raise OnlineBankingError('Bitte ein aktives V10-Zielkonto wählen.')
                    if any(row.account == source for row in batch.snapshots) and (account.kind != 'position' or account.subtype != 'depot'):
                        raise OnlineBankingError('Depotbestände benötigen ein V10-Depot.')
                    if any(row.account == source for row in (*batch.transactions, *batch.balances)) and account.kind != 'cash':
                        raise OnlineBankingError('Kontoumsätze und Salden benötigen ein V10-Geldkonto.')
                    payload = {'format':'portman-online-1','provider':provider,'source':source,'account_id':target,
                        'batch':{name:[asdict(row) for row in getattr(batch,name) if row.account == source]
                                 for name in ('transactions','balances','snapshots')}}
                    payload['batch']['warnings'] = batch.warnings
                    payload['batch']['notices'] = batch.notices
                    content = json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')
                    if any(payload['batch'][name] for name in ('transactions','balances','snapshots')):
                        document,_ = self.storage.add(DocumentUpload(PROVIDERS[provider]+'-Onlineabruf.bank.json',content),online=True)
                        documents.append(document.document_id)
            for provider,batch in entries if include_documents else ():
                assigned = any(assignments.get(source_key(provider,name)) for other,value in entries if other == provider
                               for name in value.account_names)
                for item in batch.documents:
                    if not (assigned if item.whole_customer else not batch.errors and assignments.get(source_key(provider,item.account))):
                        continue
                    _,content = self.get_online_document(owner,identity,source_key(provider,item.external_id+item.account))
                    result = self.upload_document(DocumentUpload(item.title+'.pdf',content))
                    loaded.setdefault(provider,{})[item.external_id] = result.document.document_id
                    # V10-479: Ein schon übernommener Beleg käme sonst bei jedem Abruf erneut zur Prüfung.
                    if not (result.identical_content_already_stored and self.store.previous_imports_for_documents((result.document.document_id,))):
                        documents.append(result.document.document_id)
                    else:
                        known = True
            if loaded:
                self._online_documents(loaded)
            if not documents and known:
                raise OnlineBankingError('Alle abgerufenen PDFs sind bereits übernommen oder liegen zur Prüfung bereit; es gibt nichts Neues.')
            if not documents:
                raise OnlineBankingError('Bitte mindestens eine fehlerfreie Bankquelle einem V10-Konto zuordnen.')
            self._online_bindings(assignments)
            imported = self.start_import(ImportStart(tuple(dict.fromkeys(documents))))
            job['import_job'] = imported.job_id
            return imported

    def automatically_commit_online_import(self, job):
        """Übernimmt eindeutige Online-Kandidaten; Rest bleibt in eigener Importvorschau."""
        job = self.wait(job.job_id)
        if job.state == "failed":
            return job, "Onlineabruf konnte nicht eingelesen werden."
        report = self.get_commit_report(job.import_id)
        if report is None:
            preview = self.get_import_preview(job.import_id)
            review = self.get_import_review_state(job.import_id)
            states = {state.candidate_id: state for state in review.items}
            if review.commit_blocker_code:
                return job, "Datenbestand geändert; Onlineabruf bitte in der Vorschau prüfen."
            # Eine Warnung auf Dokumentebene kann die Vollständigkeit des gesamten Abrufs betreffen.
            warned_documents = {doc.document_id for doc in preview.documents if doc.warning_messages or doc.status == "failed"}
            repeated = (self.store._duplicate_import_bank_reference_candidates(preview.items)
                        | self.store._ambiguous_document_reference_candidates(preview.items))
            snapshots = [(item.report_snapshot.depot_account_id, item.report_snapshot.as_of)
                         for item in preview.items if item.report_snapshot is not None]
            selected = set()
            confirmed_decisions = []
            for item in preview.items:
                if not (item.plugin_id or "").startswith("online."):
                    continue
                if item.report_snapshot is not None and item.document_id in warned_documents:
                    continue
                state = states[item.candidate_id]
                if item.candidate_id in repeated:
                    continue
                elif item.review_status == "information":
                    selected.add(item.candidate_id)
                elif item.kind == "CASH_BOOKING" and state.automatic_action == "link":
                    returning = self.store.returning_online_target(item)
                    # Eine bereits identifizierte Buchung soll übersprungen werden; V10-493: ohne Beleg stehen gebliebene wird wieder belegt.
                    confirmed_decisions.append(ConflictDecision(item.candidate_id, "link", target_id=returning, candidate_revision=item.revision)
                                               if returning else ConflictDecision(item.candidate_id, "ignore", candidate_revision=item.revision))
                    selected.add(item.candidate_id)
                elif state.automatic_action == "ignore":
                    selected.add(item.candidate_id)  # V10-355: der Kern ignoriert die vorhandene Buchung beim Übernehmen
                elif state.automatic_action in {"accept", "create"} and not item.conflicts:
                    selected.add(item.candidate_id)
                elif (item.kind == "CASH_BOOKING" and "accept" in state.allowed_actions
                      and not item.conflicts and not item.missing_fields and not item.missing_codes
                      and dict(item.references).get("online_external_id")
                      and all(movement.status == "ACTUAL" for movement in item.movements)):
                    # Ein vom Kern freigegebener, belegter neuer Umsatz wird angenommen.
                    confirmed_decisions.append(ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision))
                    selected.add(item.candidate_id)
                elif (item.report_snapshot is not None and "accept" in state.allowed_actions
                      and not item.conflicts and not item.missing_fields and not item.missing_codes
                      and all(w.code == "ONLINE_RETRIEVAL_DATE" for w in item.warnings)
                      and all(p.instrument_id for p in item.report_snapshot.positions)
                      and snapshots.count((item.report_snapshot.depot_account_id, item.report_snapshot.as_of)) == 1
                      and self.store.online_snapshot_auto_ready(item)):
                    confirmed_decisions.append(ConflictDecision(item.candidate_id, "accept", candidate_revision=item.revision))
                    selected.add(item.candidate_id)
            if not selected:
                return job, f"Keine eindeutige Buchung automatisch übernommen. {len(preview.items)} Vorgänge zur Prüfung."
            try:
                if confirmed_decisions:
                    preview = self.resolve_import_items(job.import_id, tuple(confirmed_decisions), preview.revision)
                self.commit_import(CommitImport(job.import_id, preview.revision, "online-auto-" + job.import_id),
                                   automatic_ids=selected)
            except ApplicationError:
                # Der normale Importkern hat die atomare Übernahme verhindert; Vorschau bleibt bestehen.
                report = self.get_commit_report(job.import_id)
                if report is None:
                    return self.get_job(job.job_id), "Automatische Übernahme nicht möglich; bitte Vorschau prüfen."
            report = self.get_commit_report(job.import_id)
        committed = self.get_import_preview(job.import_id)
        ignored = {decision.candidate_id for decision in committed.decisions if decision.decision.decision == "ignore"}
        skipped = sum(1 for item in committed.items if item.kind == "CASH_BOOKING"
                      and (item.review_status == "information" or item.candidate_id in ignored))
        skipped += len(set(report.get("linked_event_ids", ())) - set(report.get("created_event_ids", ())))
        remaining_job = self.get_job(report["review_job_id"]) if report.get("review_job_id") else self.get_job(job.job_id)
        pending = len(self.get_import_preview(remaining_job.import_id).items) if report.get("review_job_id") else 0
        message = (f"{len(report.get('created_event_ids', ()))} Buchungen automatisch übernommen · "
                   f"{skipped} Dubletten übersprungen · "
                   f"{len(report.get('report_snapshot_ids', ()))} Depotbestände übernommen · {pending} Vorgänge zur Prüfung.")
        return remaining_job, message
