@echo off
rem Lance RushCut : choix du dossier de rushs, serveur local, navigateur.
rem Double-cliquez sur ce fichier (ou sur l'icone du Bureau).
rem Astuce : glissez un dossier de rushs sur l'icone pour l'ouvrir directement.

title RushCut
cd /d "%~dp0engine"

if not exist ".venv\Scripts\python.exe" (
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

set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

echo.
echo   RushCut demarre. Laissez cette fenetre ouverte pendant que vous
echo   utilisez l'application ; fermez-la (ou Ctrl+C) pour arreter.
echo.

if "%~1"=="" (
  ".venv\Scripts\python.exe" -m rushcut.cli lancer
) else (
  ".venv\Scripts\python.exe" -m rushcut.cli lancer "%~1"
)

if errorlevel 1 pause
