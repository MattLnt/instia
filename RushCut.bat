@echo off
rem Ouvre RushCut dans sa fenetre d'application (sans console).
rem Glisser un dossier de rushs sur ce fichier l'ouvre directement.

cd /d "%~dp0engine"

if not exist ".venv\Scripts\pythonw.exe" (
  echo.
  echo   L'environnement Python n'est pas installe.
  echo   Ouvrez un terminal dans ce dossier et lancez :
  echo.
  echo      cd engine
  echo      python -m venv .venv
  echo      .venv\Scripts\python.exe -m pip install -e ".[dev]"
  echo.
  pause
  exit /b 1
)

if "%~1"=="" (
  start "" ".venv\Scripts\pythonw.exe" -m rushcut.cli fenetre
) else (
  start "" ".venv\Scripts\pythonw.exe" -m rushcut.cli fenetre "%~1"
)
