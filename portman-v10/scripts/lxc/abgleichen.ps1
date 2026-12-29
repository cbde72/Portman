# Auf dem PC: überträgt den Stand der lokalen Portman-Datenbank in den Container (docs/Proxmox-Container.md).
#   .\scripts\lxc\abgleichen.ps1 -Proxmox <Proxmox-IP> -Container <Nr>
# Der PC führt: Der Container bekommt eine Kopie. Wurde im Container etwas geändert, bricht der Abgleich ab.
param(
    [Parameter(Mandatory)][string]$Proxmox,
    [Parameter(Mandatory)][int]$Container,
    [string]$Profil = 'data\v10.1',
    [switch]$Ueberschreiben
)
$ErrorActionPreference = 'Stop'
if ($Proxmox -notmatch '^[A-Za-z0-9][A-Za-z0-9.:-]*$') { throw 'Bitte nur die IP-Adresse oder den Namen des Proxmox-Servers angeben.' }
$paket = Split-Path (Split-Path $PSScriptRoot)
Push-Location $paket
try {
    & .\.venv\Scripts\python.exe -X utf8 scripts\lxc\paket.py packen --profil $Profil --ziel data\umzug
    if ($LASTEXITCODE -ne 0) { throw 'Das Datenpaket wurde nicht erstellt. Der Container ist unverändert.' }
    Write-Host 'Übertragen (Kennwort von Proxmox eingeben, falls gefragt)'
    scp data\umzug\portman-profil.tar.gz data\umzug\portman-profil.tar.gz.sha256 "root@${Proxmox}:/root/portman-umzug/"
    if ($LASTEXITCODE -ne 0) { throw 'Die Übertragung ist fehlgeschlagen. Der Container ist unverändert.' }
    $option = if ($Ueberschreiben) { ' --ueberschreiben' } else { '' }
    $q = '/root/portman-umzug/portman-profil.tar.gz'; $z = '/root/portman-setup/portman-profil.tar.gz'
    $befehl = "pct push $Container $q $z && pct push $Container $q.sha256 $z.sha256 && pct exec $Container -- portman-daten $z$option; r=`$?; pct exec $Container -- rm -f $z; rm -f $q; exit `$r"
    ssh "root@$Proxmox" $befehl
    if ($LASTEXITCODE -eq 3) { throw 'Im Container gibt es eigene Änderungen. Zum Verwerfen dieser Änderungen mit -Ueberschreiben wiederholen.' }
    if ($LASTEXITCODE -ne 0) { throw 'Der Abgleich ist fehlgeschlagen; Meldung siehe oben.' }
    Remove-Item data\umzug\portman-profil.tar.gz, data\umzug\portman-profil.tar.gz.sha256
    Write-Host 'Abgleich abgeschlossen.'
} finally { Pop-Location }
