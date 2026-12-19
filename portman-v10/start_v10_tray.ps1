# Startet Portman V10 als Hintergrundanwendung (Tray-Symbol, ohne Konsole) – docs/Hintergrunddienst.md.
# Ein zweiter Start desselben Profils öffnet nur den Browser.
#   -Profil <Ordner>   Profilverzeichnis (Vorgabe: PORTMAN_V10_WEB_DATA, sonst die im Tray-Menü "Datenbank"
#                      gewaehlte, sonst data\web-test)
#   -Port <Zahl>       Vorgabe 8765
#   -Autostart         legt eine Verknüpfung im Autostart-Ordner an (nur auf ausdrücklichen Wunsch)
#   -KeinAutostart     entfernt diese Verknüpfung wieder
param(
    [string]$Profil = $env:PORTMAN_V10_WEB_DATA,
    [int]$Port = 8765,
    [switch]$Autostart,
    [switch]$KeinAutostart
)
$ErrorActionPreference = 'Stop'
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) { throw "V10-.venv fehlt: $pythonw" }

$shortcut = Join-Path ([Environment]::GetFolderPath('Startup')) 'Portman V10.lnk'
if ($KeinAutostart) {
    if (Test-Path -LiteralPath $shortcut) { Remove-Item -LiteralPath $shortcut; Write-Host "Autostart entfernt: $shortcut" }
    else { Write-Host 'Kein Autostart eingetragen.' }
    return
}
if ($Autostart) {
    $shell = New-Object -ComObject WScript.Shell
    $link = $shell.CreateShortcut($shortcut)
    $link.TargetPath = (Get-Command powershell.exe).Source
    # Ohne -Profil folgt der Autostart der im Tray gewaehlten Datenbank.
    $profilArg = if ($Profil) { " -Profil `"$Profil`"" } else { '' }
    $link.Arguments = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$PSCommandPath`"$profilArg -Port $Port"
    $link.WorkingDirectory = $PSScriptRoot
    $link.Save()
    Write-Host "Autostart eingetragen: $shortcut (entfernen mit -KeinAutostart)"
    return
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
& $python -c "import waitress, pystray, PIL" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Tray-Abhaengigkeiten fehlen. Installieren: .\.venv\Scripts\python.exe -m pip install -e '.[web,tray]'"
}

$env:PYTHONPATH = Join-Path $PSScriptRoot 'src'
# Lokaler Dataserver: bestehende explizite Einstellungen bleiben erhalten.
if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_DATASERVER_URL) -or $env:PORTMAN_V10_DATASERVER_URL.TrimEnd('/') -eq 'http://gotify:8765') {
    $env:PORTMAN_V10_DATASERVER_URL = 'http://192.168.22.81:8765'
}
if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_FX_API_URL) -or $env:PORTMAN_V10_FX_API_URL.TrimEnd('/') -in @('http://gotify:8765', 'http://gotify:8765/api/v1')) {
    $env:PORTMAN_V10_FX_API_URL = 'http://192.168.22.81:8765/api/v1'
}
if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_FACTSHEET_API_URL) -or $env:PORTMAN_V10_FACTSHEET_API_URL.TrimEnd('/') -eq 'http://gotify:8765') {
    $env:PORTMAN_V10_FACTSHEET_API_URL = 'http://192.168.22.81:8765'
}
$env:PORTMAN_V10_BRANCH = (& git -C $PSScriptRoot rev-parse --abbrev-ref HEAD).Trim()
$env:PORTMAN_V10_COMMIT = (& git -C $PSScriptRoot rev-parse --short HEAD).Trim()
$trayArgs = @('-m', 'portman_v10.tray', '--port', $Port)
if ($Profil) { $trayArgs += @('--profil', "`"$Profil`"") }
Start-Process -FilePath $pythonw -ArgumentList $trayArgs -WorkingDirectory $PSScriptRoot
$shown = if ($Profil) { $Profil } else { 'gewaehltes Profil (Tray-Menü "Datenbank")' }
Write-Host "Portman V10 startet im Hintergrund (Tray-Symbol). Profil: $shown; Protokoll: <Profil>\hintergrund\tray.log"
