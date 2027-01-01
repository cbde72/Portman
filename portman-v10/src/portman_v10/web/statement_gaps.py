"""V10-499: Anzeige der Auszüge, deren Startsaldo nicht an den Kontostand anschließt. Nur Darstellung, Werte aus dem Kern."""

from __future__ import annotations

from flask import url_for

from portman_v10.application.contracts import ApplicationError
from portman_v10.web.neu import de_number


def gap_view(gap, account_name: str) -> dict:
    """Titel, Erklärung und Ziel einer Saldenlücke."""
    def money(text: str) -> str:
        return f"{de_number(text, min_decimals=2)} {'€' if gap.currency == 'EUR' else gap.currency}"

    more = not gap.difference.startswith("-")
    since = f" Zuletzt passte der Auszug mit Startsaldo vom {gap.last_match:%d.%m.%Y}." if gap.last_match else ""
    if gap.stale_closing:
        return {
            "title": f"{account_name}: Kontoauflösung passt nicht mehr",
            "text": f"Nach der Auflösung am {gap.day:%d.%m.%Y} stehen noch {money(gap.booked)} im Konto. Ein später importierter Auszug hat den "
                    "Restsaldo geändert; die Umbuchung lässt sich berichtigen.",
            "link": url_for("neu_opening_correction_page"), "action": "Korrektur prüfen"}
    if gap.undercounted_start:
        return {
            "title": f"{account_name}: Startsaldo gilt einen Tag zu spät",
            "text": f"Die ersten Buchungen des Kontos fehlen im Kontostand. Am {gap.day:%d.%m.%Y} nennt der Auszug {money(gap.stated)}, "
                    f"gebucht sind {money(gap.booked)}.",
            "link": url_for("neu_opening_correction_page"), "action": "Korrektur prüfen"}
    return {
        "title": f"{account_name}: Auszug schließt nicht an den Kontostand an",
        "text": f"Der Startsaldo vom {gap.day:%d.%m.%Y} ist {money(gap.stated)}, gebucht sind {money(gap.booked)}: "
                f"{money(gap.difference.lstrip('-'))} {'zu wenig' if more else 'zu viel'} in Portman.{since} "
                f"{'Vermutlich fehlt davor ein Auszug oder eine Buchung' if more else 'Vermutlich fehlt davor ein Auszug, oder eine Buchung ist doppelt'}.",
        "link": url_for("account_detail", account_id=gap.account_id), "action": "Konto ansehen"}


def gap_views(load, accounts) -> tuple[dict, ...]:
    """Ansichten für eine Seite; ist gerade keine Prüfung möglich, bleibt die Seite ohne diese Warnung nutzbar."""
    try:
        gaps = load()
    except ApplicationError:
        return ()
    if not gaps:
        return ()
    names = {account.account_id: account.name for account in accounts()}
    return tuple(gap_view(gap, names.get(gap.account_id, "Konto")) for gap in gaps)
