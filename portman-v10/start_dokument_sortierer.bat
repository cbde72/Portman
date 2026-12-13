@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Die V10-Python-Umgebung fehlt. Bitte zuerst die V10-Umgebung einrichten.
  pause
  exit /b 1
)
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
".venv\Scripts\python.exe" -m portman_v10.document_sorter_gui
if errorlevel 1 pause
endlocal
