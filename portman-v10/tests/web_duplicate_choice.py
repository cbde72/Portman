"""Testhilfe (V10-119): Zeigt der Upload „Beleg bereits importiert“, wie ein Nutzer eine Auswahl absenden."""
import re


def follow_duplicate_choice(client, response, base_url, headers=None, choice="overwrite"):
    """Gibt die Antwort unverändert zurück, außer es erscheint die Auswahlseite; dann wird `choice` gesendet."""
    if response.status_code != 200:
        return response
    html = response.get_data(as_text=True)
    if 'id="duplicate-choice"' not in html:
        return response
    form = html[html.index('id="duplicate-choice"'):]
    data = {
        "_csrf_token": re.search(r'name="_csrf_token" value="([^"]+)"', form).group(1),
        "expected_data_revision": re.search(r'name="expected_data_revision" value="(\d+)"', form).group(1),
        "document_id": re.findall(r'name="document_id" value="([^"]+)"', form),
        "choice": choice,
    }
    if 'name="table_preview" value="1"' in form:
        data["table_preview"] = "1"
    return client.post("/imports/duplicates", data=data, base_url=base_url,
                       headers=headers or {"Origin": base_url, "Referer": base_url + "/"})
