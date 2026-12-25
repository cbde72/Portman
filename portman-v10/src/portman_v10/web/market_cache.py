"""Webansicht für den lokalen Analysecache; Finanz- und Qualitätsregeln liegen im Kern."""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import logging
import re
import secrets
import sqlite3
from threading import Lock, Thread

from flask import abort, make_response, redirect, render_template, request, session, url_for

from portman_v10.application.optimization_periods import PERIODS, period_range
from portman_v10.web.neu import NEU_NAV, optimization_charts
from portman_v10.web.optimization_extra import depots_changed, form_state, practice_chart

METHODS = (("min_volatility", "Minimum-Volatilität"), ("hrp", "Hierarchical Risk Parity (HRP)"),
           ("max_sharpe", "Maximale Sharpe-Ratio"), ("efficient_return", "Minimales Risiko bei Zielrendite"),
           ("efficient_risk", "Maximale Rendite bei Risikolimit"), ("max_utility", "Nutzenoptimierung"),
           ("equal_weight", "Gleichgewichtung"), ("inverse_volatility", "Inverse Volatilität"),
           ("max_return", "Renditemaximum ohne Risikolimit"),
           ("min_semivariance", "Minimale Semivarianz"), ("semivariance_return", "Semivarianz bei Zielrendite"),
           ("min_cvar", "Minimaler CVaR · Tagesverluste"), ("cvar_return", "CVaR bei Zielrendite"),
           ("min_cdar", "Minimaler CDaR · Rückgänge"), ("cdar_return", "CDaR bei Zielrendite"),
           ("risk_parity", "Risikoparität unter Positionsgrenze"), ("max_diversification", "Maximale Diversifikation"),
           ("min_correlation", "Minimum-Korrelation"), ("tracking_return", "Minimale Depotabweichung bei Zielrendite"),
           ("min_turnover", "Minimale Umschichtung bei Risikolimit"),
           ("min_max_drawdown", "Minimaler maximaler Rückgang · additiv"), ("min_mad", "Minimale absolute Abweichung · MAD"),
           ("min_average_loss", "Minimale durchschnittliche Tagesverluste"),
           ("regularized_volatility", "Minimum-Volatilität mit L2-Streuung"), ("max_entropy_return", "Maximale Gewichtsentropie bei Zielrendite"),
           ("kelly", "Kelly-Wachstumsoptimierung · ohne Hebel"), ("min_drawdown_rms", "Minimale quadratische Rückgangstiefe · additiv"),
           ("min_worst_day", "Minimaler schlechtester Tagesverlust"), ("robust_return", "Robuste Rendite mit Unsicherheitsabschlag"),
           ("max_entropy_risk", "Maximale Gewichtsentropie bei Risikolimit"),
           ("max_sortino", "Maximale Sortino-Ratio"), ("max_omega", "Maximale Omega-Ratio · positiver Überschuss"),
           ("min_regret", "Minimaler maximaler Renditerückstand · historisch"),
           ("min_window_risk", "Minimum-Risiko über drei Zeitfenster"),
           ("return_turnover", "Renditemaximum mit Umschichtungsbudget"),
           ("ewma_min_volatility", "EWMA-Minimum-Volatilität"),
           ("kelly_cvar", "Kelly mit CVaR-Tageslimit"), ("cvar_turnover", "Minimaler CVaR mit Umschichtungsbudget"),
           ("risk_budget", "Individuelle Risikobudgets"), ("tracking_cvar", "Depotnähe mit CVaR-Limit"),
           ("robust_cvar", "Robuster CVaR über drei Zeitfenster"),
           ("return_cvar", "Renditemaximum mit CVaR-Limit"),
           ("min_volatility_spread", "Minimum-Volatilität mit Mindeststreuung"),
           ("max_window_return", "Robuste Rendite über drei Zeitfenster"))

METHOD_GROUPS = tuple({"id": key, "title": title, "description": description,
                       "methods": tuple((code, dict(METHODS)[code]) for code in codes)}
                      for key, title, description, codes in (
    ("rendite", "Rendite & Risiko", "Renditeziele, Schwankung und robuste Schätzungen.",
     ("min_volatility", "max_sharpe", "efficient_return", "efficient_risk", "max_utility", "max_return", "regularized_volatility", "robust_return", "min_window_risk", "ewma_min_volatility", "return_cvar", "max_window_return")),
    ("verluste", "Verluste", "Verlusttage, Rückgänge und Abweichungen begrenzen.",
     ("min_semivariance", "semivariance_return", "min_cvar", "cvar_return", "min_cdar", "cdar_return", "min_max_drawdown", "min_mad", "min_average_loss", "min_drawdown_rms", "min_worst_day", "min_regret", "robust_cvar")),
    ("streuung", "Streuung", "Kapitalgewichte und Risikobeiträge verteilen.",
     ("hrp", "equal_weight", "inverse_volatility", "risk_parity", "max_diversification", "min_correlation", "max_entropy_return", "max_entropy_risk", "risk_budget", "min_volatility_spread")),
    ("depot", "Depot & Umschichtung", "Gewichte mit der bewerteten Ist-Auswahl vergleichen.",
     ("tracking_return", "min_turnover", "return_turnover", "cvar_turnover", "tracking_cvar")),
    ("kennzahlen", "Kennzahlen & Wachstum", "Wachstum und Renditeverhältnisse optimieren.",
     ("kelly", "max_sortino", "max_omega", "kelly_cvar")),
))

PROVIDERS = (("yahoo", "Yahoo Finance"), ("alpha_vantage", "Alpha Vantage"), ("eodhd", "EODHD"),
             ("twelve_data", "Twelve Data"), ("sifting", "SiftingIO"), ("tiingo", "Tiingo"),
             ("finnhub", "Finnhub"), ("leeway", "Leeway"), ("quandl", "Nasdaq Data Link"),
             ("fmp", "Financial Modeling Prep"), ("marketstack", "Marketstack"), ("coingecko", "CoinGecko"))


PARAMETERS = (("risk_free_rate", "2"), ("target_return", "8"), ("target_risk", "15"), ("risk_aversion", "1"), ("beta", "95"),
              ("regularization", "1"), ("robustness", "1"), ("ratio_target", "0"), ("turnover_limit", "10"), ("ewma_halflife", "63"),
              ("cvar_limit", "1"), ("minimum_effective", "2"))


def register_market_cache(app, workflow, *, branch, commit, profile):
    lock = Lock()
    state = {"job": None}
    app.extensions["market_cache_job"] = state

    def parse(values):
        symbol = values.get("isin", "").strip().upper()
        if symbol and not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,31}", symbol):
            raise ValueError("Bitte eine gültige ISIN oder Symbolkennung eingeben.")
        provider = values.get("provider", "yahoo")
        if provider not in dict(PROVIDERS):
            raise ValueError("Bitte eine angebotene Kursquelle wählen.")
        end = date.fromisoformat(values.get("end") or (date.today() - timedelta(days=1)).isoformat())
        start = date.fromisoformat(values.get("start") or (end - timedelta(days=365)).isoformat())
        if start > end or end >= date.today() or end - start > timedelta(days=36525):
            raise ValueError("Bitte einen Zeitraum bis gestern mit höchstens 100 Jahren wählen.")
        return symbol, start, end, provider

    def snapshot():
        with lock:
            job = state["job"]
            return dict(job) if job else None

    def page(error=None, status=200):
        values = request.form if request.method == "POST" else request.args
        try:
            symbol, start, end, provider = parse(values)
        except ValueError as failure:
            symbol, start, end, provider = "", date.today() - timedelta(days=366), date.today() - timedelta(days=1), "yahoo"
            error, status = "Ungültige Eingabe: " + str(failure), 400
        quality = None
        if symbol and not error:
            try:
                quality = workflow.market_cache_quality(symbol, start, end, provider)
            except (OSError, ValueError, sqlite3.Error) as failure:
                error = "Lokale Datenprüfung fehlgeschlagen: " + str(failure)
        return render_template("neu/kurscache.html", nav=NEU_NAV, active="neu_market_cache",
                               branch=branch, commit=commit, profile=profile, providers=PROVIDERS,
                               symbol=symbol, start=start.isoformat(), end=end.isoformat(), provider=provider,
                               quality=quality, error=error, job=snapshot(),
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))), status

    @app.get("/neu/kurscache")
    def neu_market_cache():
        return page()

    @app.post("/neu/kurscache/alle")
    @app.post("/neu/kurscache/aktualisieren")
    def neu_market_cache_refresh():
        bulk = request.path.endswith("/alle")
        values = request.form.to_dict()
        if bulk:
            values["isin"] = ""
        try:
            symbol, start, end, provider = parse(values)
            if not symbol and not bulk:
                raise ValueError("Bitte eine ISIN oder Symbolkennung eingeben.")
        except ValueError as failure:
            return page(str(failure), 400)
        with lock:
            if state["job"] and not state["job"]["done"]:
                return "Eine Kursaktualisierung läuft bereits. Bitte warten.", 409
            job = {"id": secrets.token_hex(16), "symbol": "Alle Wertpapiere" if bulk else symbol, "start": start.isoformat(), "end": end.isoformat(),
                   "provider": provider, "done": False, "message": "Kurse werden vom Dataserver geladen.",
                   "result": None, "error": None}
            state["job"] = job
        full = request.form.get("full") == "1"

        def progress(message):
            with lock:
                job["message"] = message

        def run():
            try:
                result = (workflow.refresh_all_market_cache(start, end, provider, full, progress) if bulk else
                          workflow.refresh_market_cache(symbol, start, end, provider, full, progress))
                with lock:
                    job["result"] = result
            except Exception:
                logging.getLogger(__name__).exception("Analysecache-Aktualisierung fehlgeschlagen")
                with lock:
                    job["error"] = "Die Aktualisierung ist fehlgeschlagen. Vorhandene lokale Daten bleiben verfügbar."
            finally:
                with lock:
                    job["done"] = True
        thread = Thread(target=run, name="portman-kurscache", daemon=True)
        state["thread"] = thread
        thread.start()
        return redirect(url_for("neu_market_cache", isin=symbol, start=start.isoformat(), end=end.isoformat(), provider=provider), code=303)

    @app.get("/neu/kurscache/status/<job_id>")
    def neu_market_cache_status(job_id):
        job = snapshot()
        if job is None or job["id"] != job_id:
            abort(404)
        response = make_response(render_template("neu/_kurscache_status.html", job=job))
        if job["done"] and request.headers.get("HX-Request") == "true":
            response.headers["HX-Refresh"] = "true"
        return response

    def optimization_inputs(values, saved):
        """Eingaben der Anfrage; was fehlt, kommt aus den gespeicherten Einstellungen (nur beim Öffnen)."""
        depots = tuple(dict.fromkeys(item for item in values.getlist("depot") if item)) if "depot" in values else tuple(saved.get("depots", ()))
        period = values.get("period") or ("custom" if "start" in values or "end" in values else saved.get("period", "1y"))
        merged = {"provider": values.get("provider") or saved.get("provider", "yahoo")}
        for key in ("start", "end"):
            merged[key] = values.get(key) or saved.get(key, "")
        if period == "custom":
            _, start, end, provider = parse(merged)
        else:
            _, _, _, provider = parse({"provider": merged["provider"]})
            start, end = period_range(period, date.today())
        return depots, period, start, end, provider

    def model_inputs(values, saved):
        method, cap = values.get("method", saved.get("method", "min_volatility")), values.get("cap", saved.get("cap", "100"))
        stored = saved.get("parameters", {})
        return method if method in dict(METHODS) else "min_volatility", cap, {key: values.get(key, stored.get(key, default)) for key, default in PARAMETERS}

    @app.post("/neu/optimierung/auswahl")
    def neu_optimization_selection():
        """Depot, Zeitraum und Auswahl merken und die Seite damit neu öffnen."""
        try:
            as_of = date.fromisoformat(request.form.get("as_of") or date.today().isoformat())
            depots, period, start, end, provider = optimization_inputs(request.form, {})
        except ValueError:
            return neu_market_optimization()               # zeigt die Meldung neben den Eingaben
        method, cap, parameters = model_inputs(request.form, {})
        workflow.save_optimization_settings(form_state(request.form, depots=depots, period=period, start=start.isoformat(), end=end.isoformat(),
                                                       provider=provider, method=method, cap=cap, parameters=parameters))
        return redirect(url_for("neu_market_optimization", **({} if as_of == date.today() else {"as_of": as_of.isoformat()})), code=303)

    @app.post("/neu/optimierung/zuruecksetzen")
    def neu_optimization_reset():
        workflow.save_optimization_settings({})
        return redirect(url_for("neu_market_optimization"), code=303)

    @app.post("/neu/optimierung/vergleich")
    @app.route("/neu/optimierung", methods=["GET", "POST"])
    def neu_market_optimization():
        posted = request.method == "POST"
        values = request.form if posted else request.args
        saved = {} if posted else workflow.get_optimization_settings()
        result, error, status = None, None, 200
        selected_symbols = tuple(dict.fromkeys(symbol for raw in values.getlist("symbols")
                                               for symbol in re.split(r"[\s,;]+", raw.strip().upper()) if symbol))
        depots, period, limited_by = (), "1y", None
        as_of = date.today()
        selection = {"items": [], "depots": []}
        excluded = []
        risk_budget_values = {}
        method, cap, parameters = model_inputs(values, saved)
        show_all = values.get("show_all", "1" if saved.get("show_all") else "") == "1"
        no_sales = values.get("no_sales", "1" if saved.get("no_sales") else "") == "1"
        fresh, minimum = values.get("fresh") or "0", values.get("minimum") or saved.get("minimum", "0")
        start, end, provider = date.today() - timedelta(days=366), date.today() - timedelta(days=1), "yahoo"
        try:
            depots, period, start, end, provider = optimization_inputs(values, saved)
            as_of = date.fromisoformat(values.get("as_of") or date.today().isoformat())
            if as_of > date.today():
                raise ValueError("Der Depotstichtag darf nicht in der Zukunft liegen.")
            try:
                selection = workflow.optimization_selection(as_of, depots, start=start, end=end, provider=provider)
            except ValueError:
                if "depot" in values or not depots:
                    raise
                depots = ()                                # gemerktes Depot gibt es nicht mehr
                selection = workflow.optimization_selection(as_of, depots, start=start, end=end, provider=provider)
            items = selection["items"]
            if (not posted and "symbols" not in values and values.get("selection_loaded") != "1") or depots_changed(values, depots):
                off, extra = ((), ()) if posted else (saved.get("off", ()), saved.get("extra", ()))
                selected_symbols = tuple(row["isin"] for row in items if (row["held"] and row["isin"] not in off) or row["isin"] in extra)
            prepared = workflow.prepare_optimization_selection(selection, selected_symbols)
            selected_symbols, excluded = prepared["symbols"], prepared["excluded"]
            if period == "max":
                first_days = [(row["first_day"], row["name"]) for row in items if row["isin"] in selected_symbols and row.get("first_day")]
                if first_days:
                    day, limited_by = max(first_days)
                    start = max(start, date.fromisoformat(day))
                else:
                    start = end - timedelta(days=365)
            budgets = saved.get("risk_budgets", {})
            risk_budget_values = {row["isin"]: values.get("risk_budget_"+row["isin"], budgets.get(row["isin"], "1")) for row in items}
            if posted:
                try:
                    workflow.save_optimization_settings(form_state(values, depots=depots, period=period, start=start.isoformat(), end=end.isoformat(),
                                                                   provider=provider, method=method, cap=cap, parameters=parameters))
                except OSError:
                    logging.getLogger(__name__).exception("Optimierungseinstellungen nicht gespeichert")
                if len(selected_symbols) < 2:
                    raise ValueError("Bitte mindestens zwei Wertpapiere mit jeweils mindestens 60 gültigen EUR-Kurstagen auswählen.")
                options = {key: str(Decimal(value) if key in ("risk_aversion", "regularization", "robustness", "ewma_halflife", "minimum_effective") else Decimal(value)/100) for key, value in parameters.items()}
                options["risk_budgets"] = {symbol: risk_budget_values.get(symbol, "1") for symbol in selected_symbols}
                result = workflow.optimise_market_cache(selected_symbols, start, end, provider, method, str(Decimal(cap) / 100),
                                                       as_of=as_of, account_ids=depots, selection=selection, options=options, compare=request.path.endswith("/vergleich"),
                                                       plan={"fresh": fresh, "minimum": minimum, "allow_sales": not no_sales})
        except (ValueError, InvalidOperation) as failure:
            error, status = str(failure), 400
        except Exception:
            logging.getLogger(__name__).exception("Portfoliooptimierung fehlgeschlagen")
            error, status = "Die Modellrechnung konnte nicht abgeschlossen werden. Bitte Daten und Einstellungen prüfen.", 400
        instrument_names = {row["isin"]: row["name"] for row in selection["items"] if row.get("isin") and row.get("name")}
        method_descriptions = {code: f"{group['title']}: {group['description']}"
                               for group in METHOD_GROUPS for code, _ in group["methods"]}
        return render_template("neu/optimierung.html", nav=NEU_NAV, active="neu_market_optimization",
                               branch=branch, commit=commit, profile=profile, providers=PROVIDERS,
                               selection=selection, selected_symbols=selected_symbols, excluded=excluded, selected_depots=depots,
                               rows=[row for row in selection["items"] if row["held"] or show_all or row["isin"] in selected_symbols],
                               periods=PERIODS, period=period, limited_by=limited_by, show_all=show_all, no_sales=no_sales, fresh=fresh, minimum=minimum,
                               practice_chart=practice_chart(result.get("practice")) if result else None,
                               instrument_names=instrument_names, method_descriptions=method_descriptions,
                               as_of=as_of.isoformat(), start=start.isoformat(), end=end.isoformat(), provider=provider,
                               methods=METHODS, method_labels=dict(METHODS), method_groups=METHOD_GROUPS,
                               active_method_group=next((group["id"] for group in METHOD_GROUPS if method in dict(group["methods"])), METHOD_GROUPS[0]["id"]),
                               parameters=parameters, risk_budget_values=risk_budget_values, method=method, cap=cap,
                               result=result, charts=optimization_charts(result) if result else None, error=error,
                               csrf_token=session.setdefault("v10_csrf_token", secrets.token_urlsafe(32))), status
