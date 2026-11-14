$ErrorActionPreference = 'Stop'
Push-Location (Split-Path $PSScriptRoot -Parent)
$previousPythonPath = $env:PYTHONPATH
try {
    $python = Join-Path (Get-Location) '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        throw 'V10-Umgebung fehlt. Zuerst: python -m venv .venv'
    }
    $env:PYTHONPATH = Join-Path (Get-Location) 'src'
    $corpusBaseline = Join-Path (Get-Location) 'data\parser-corpus\basis-0.9.1.json'
    if (Test-Path -LiteralPath $corpusBaseline) {
        $corpusPaths = Join-Path (Get-Location) 'data\parser-corpus\baseline-paths.local.json'
        if (-not (Test-Path -LiteralPath $corpusPaths)) {
            throw 'Parser-Update-Sperre: lokale baseline-paths.local.json fehlt.'
        }
        & $python scripts\parser_corpus.py data --baseline $corpusBaseline --baseline-files $corpusPaths --quiet-gate
        if ($LASTEXITCODE -ne 0) { throw 'Parser-Update-Sperre: lokaler Referenzkorpus fehlt oder Parserkennzahlen haben sich verschlechtert.' }
    }
    & $python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Prüfungen fehlgeschlagen.' }
} finally {
    $env:PYTHONPATH = $previousPythonPath
    Pop-Location
}
