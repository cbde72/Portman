Set-Location -LiteralPath 'C:\Users\chris\Desktop\programming\PortmanV10\portman-v10'

$pdf = 'C:\Users\chris\Desktop\history\comdirect\2026\Ertragsgutschriften\Ertragsgutschrift_39,002_St._593399_(ISH.S.EUROP.MID_200_U.ETF)_vom_15.09.2026_C104EA.pdf'

if (-not (Test-Path -LiteralPath $pdf -PathType Leaf)) {
    Write-Host 'PDF nicht gefunden. Bitte den Pfad pruefen.'
    return
}

$vorher = $env:PYTHONPATH
try {
    Write-Host "`n=== A: Installierter Parser ==="
    $env:PYTHONPATH = 'src'
    & .\.venv\Scripts\python.exe .\scripts\demo_import_preview.py --pdf $pdf

    Write-Host "`n=== B: Lokaler Parser ==="
    $env:PYTHONPATH = 'src;..\portman-parsers\src'
    & .\.venv\Scripts\python.exe .\scripts\demo_import_preview.py --pdf $pdf
}
finally {
    $env:PYTHONPATH = $vorher
}