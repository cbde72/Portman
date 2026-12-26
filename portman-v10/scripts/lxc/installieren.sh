#!/usr/bin/env bash
# Im Container oder in einer Debian-VM als root: installiert Portman V10, spielt die Daten ein und richtet HTTPS mit Anmeldung ein.
# Kann nach einem Abbruch erneut gestartet werden; vorhandene Daten und das Kennwort bleiben dann erhalten.
set -euo pipefail
SETUP=$(cd "$(dirname "$0")" && pwd)
QUELLE=${QUELLE:-https://github.com/cbde72/Portman.git}
cd /   # der Benutzer portman darf /root nicht lesen
export DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8

echo "-- Systempakete"
apt-get update -q
apt-get install -y -q ca-certificates curl git python3 python3-venv openssl iproute2 caddy
systemctl stop caddy   # bis zur Einrichtung keine Vorgabeseite ausliefern

echo "-- Benutzer und Ordner"
id portman >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/portman --shell /usr/sbin/nologin portman
install -d -o portman -g portman -m 700 /var/lib/portman /var/lib/portman/belege
install -d -o portman -g portman -m 755 /opt/portman

echo "-- Programm"
als_portman() { runuser -u portman -- env HOME=/var/lib/portman "$@"; }
[ -d /opt/portman/repo/.git ] || als_portman git clone -q --branch main "$QUELLE" /opt/portman/repo
[ -x /opt/portman/uv/bin/uv ] || als_portman python3 -m venv /opt/portman/uv
als_portman /opt/portman/uv/bin/pip install -q uv
# Dieselbe Python-Version wie auf dem PC, damit Tests und gespeicherte Ergebnisse gelten.
[ -x /opt/portman/venv/bin/python ] || als_portman /opt/portman/uv/bin/uv venv -q --python 3.14 /opt/portman/venv
install -m 755 "$SETUP/adresse-setzen.sh" /usr/local/sbin/portman-adresse
install -m 755 "$SETUP/daten-einspielen.sh" /usr/local/sbin/portman-daten
install -m 755 "$SETUP/aktualisieren.sh" /usr/local/sbin/portman-aktualisieren
install -m 755 "$SETUP/aufraeumen.sh" /usr/local/sbin/portman-aufraeumen
install -d /usr/local/lib/portman
install -m 644 "$SETUP/paket.py" "$SETUP/requirements.txt" /usr/local/lib/portman/
als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python -r /usr/local/lib/portman/requirements.txt
als_portman /opt/portman/uv/bin/uv pip install -q --python /opt/portman/venv/bin/python --no-deps -e /opt/portman/repo/portman-parsers -e /opt/portman/repo/portman-v10
# Rechenpakete auf diesem Prozessor ausprobieren (z. B. ohne AVX).
als_portman /opt/portman/venv/bin/python - <<'PY'
import numpy, scipy.linalg, sklearn, cvxpy
x = cvxpy.Variable(3)
problem = cvxpy.Problem(cvxpy.Minimize(cvxpy.sum_squares(x)), [cvxpy.sum(x) == 1, x >= 0])
problem.solve()
assert abs(problem.value - 1 / 3) < 1e-4
import pypfopt, pypdfium2, portman_parsers, portman_v10.tray, portman_v10.web.server
print("Rechenpakete laufen auf diesem Prozessor.")
PY

echo "-- Dienst"
cat > /etc/systemd/system/portman.service <<'UNIT'
[Unit]
Description=Portman V10
After=network-online.target
Wants=network-online.target

[Service]
User=portman
Group=portman
UMask=0077
WorkingDirectory=/opt/portman/repo/portman-v10
Environment=PYTHONUTF8=1 LC_ALL=C.UTF-8
ExecStart=/opt/portman/venv/bin/python -m portman_v10.tray --profil /var/lib/portman/profil --port 8765 --ohne-symbol --kein-browser
# Strg+C beendet Portman geordnet
KillSignal=SIGINT
TimeoutStopSec=60
Restart=on-failure
RestartSec=10
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable -q portman

if [ -e /var/lib/portman/profil/v10.sqlite ]; then
  echo "-- Daten sind schon eingespielt und bleiben unverändert"
  systemctl restart portman
else
  echo "-- Daten einspielen"
  portman-daten "$SETUP/portman-profil.tar.gz"
fi

echo "-- HTTPS und Anmeldung"
portman-adresse
rm -f "$SETUP/portman-profil.tar.gz"   # Kopie im Container; das Original bleibt auf dem Host und auf dem PC
