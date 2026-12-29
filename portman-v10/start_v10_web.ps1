$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "V10-.venv fehlt: $python"
}

Push-Location $PSScriptRoot
$previousPythonPath = $env:PYTHONPATH
$previousDataDir = $env:PORTMAN_V10_WEB_DATA
$previousDataServerUrl = $env:PORTMAN_V10_DATASERVER_URL
$previousFxApiUrl = $env:PORTMAN_V10_FX_API_URL
$previousFactsheetApiUrl = $env:PORTMAN_V10_FACTSHEET_API_URL
$server = $null
try {
    $env:PYTHONPATH = Join-Path $PSScriptRoot 'src'
    if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_DATASERVER_URL) -or $env:PORTMAN_V10_DATASERVER_URL.TrimEnd('/') -eq 'http://gotify:8765') {
        $env:PORTMAN_V10_DATASERVER_URL = 'http://192.168.22.81:8765'
    }
    if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_FX_API_URL) -or $env:PORTMAN_V10_FX_API_URL.TrimEnd('/') -in @('http://gotify:8765', 'http://gotify:8765/api/v1')) {
        $env:PORTMAN_V10_FX_API_URL = 'http://192.168.22.81:8765/api/v1'
    }
    if ([string]::IsNullOrWhiteSpace($env:PORTMAN_V10_FACTSHEET_API_URL) -or $env:PORTMAN_V10_FACTSHEET_API_URL.TrimEnd('/') -eq 'http://gotify:8765') {
        $env:PORTMAN_V10_FACTSHEET_API_URL = 'http://192.168.22.81:8765'
    }
    & $python -c "from importlib.metadata import version; import flask, portman_parsers, fints, requests; print('Flask', version('Flask'), '| fints', version('fints'), '| requests', version('requests'), '| portman-parsers', version('portman-parsers'))"
    if ($LASTEXITCODE -ne 0) {
        throw "Web-/Online-Abhaengigkeit oder Parser fehlt in der V10-.venv. Web und Onlineabruf installieren: .\.venv\Scripts\python.exe -m pip install -e '.[web]'; Parser-Pin installieren: .\.venv\Scripts\python.exe -m pip install -r requirements-parser.txt"
    }

    $portProbe = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Parse('127.0.0.1'), 8765)
    try {
        $portProbe.Start()
    } catch {
        throw 'Port 8765 ist bereits belegt. Beenden Sie gezielt den zugehoerigen V10-Webserver und starten Sie erneut; ein vorhandener /health-Endpunkt wird nicht als eigener Server akzeptiert.'
    } finally {
        $portProbe.Stop()
    }

    $branch = (& git rev-parse --abbrev-ref HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $branch) { throw 'Git-Branch konnte nicht ermittelt werden.' }
    if ($branch -match 'parser') { throw "Start auf unzulaessigem Branch '$branch' abgebrochen." }
    $commit = (& git rev-parse --short HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $commit) { throw 'Git-Commit konnte nicht ermittelt werden.' }

    $dataDir = Join-Path $PSScriptRoot 'data\web-test-neu-2026-11-25-v034'
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
    $env:PORTMAN_V10_WEB_DATA = $dataDir

    $server = Start-Process -FilePath $python -ArgumentList @('-m', 'portman_v10.web.server') -WorkingDirectory $PSScriptRoot -PassThru -NoNewWindow
    $uri = 'http://127.0.0.1:8765/'
    $healthUri = 'http://127.0.0.1:8765/health'
    $ready = $false
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        if ($server.HasExited) { throw "Lokaler Webserver wurde mit Exitcode $($server.ExitCode) beendet. Pruefen Sie die sichtbare Servermeldung oben." }
        try {
            $response = Invoke-WebRequest -Uri $healthUri -TimeoutSec 1 -UseBasicParsing
            if ($response.StatusCode -eq 200 -and $response.Content -eq 'ok') { $ready = $true; break }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $ready) { throw 'Lokaler Webserver wurde nicht rechtzeitig erreichbar; pruefen Sie die sichtbare Servermeldung oben.' }

    Write-Host "Web-Testoberfläche bereit: $uri"
    Write-Host "Branch: $branch | Commit: $commit | Datenbankprofil: data/web-test-neu-2026-11-12"
    Start-Process $uri
    Write-Host 'Der Server laeuft. Mit Strg+C beenden.'
    Wait-Process -Id $server.Id
} finally {
    if ($server -and -not $server.HasExited) { $server.Kill($true); $server.WaitForExit() }
    $env:PYTHONPATH = $previousPythonPath
    $env:PORTMAN_V10_WEB_DATA = $previousDataDir
    $env:PORTMAN_V10_DATASERVER_URL = $previousDataServerUrl
    $env:PORTMAN_V10_FX_API_URL = $previousFxApiUrl
    $env:PORTMAN_V10_FACTSHEET_API_URL = $previousFactsheetApiUrl
    Pop-Location
}
