@echo off
rem Lance RushCut : demarre le serveur local et ouvre le navigateur.
rem Double-cliquez sur ce fichier (ou sur le raccourci du Bureau).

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

rem Le dossier de rushs. Modifiez cette ligne pour pointer ailleurs,
rem ou glissez un dossier sur ce fichier pour l'ouvrir a la place.
set "RUSHS=%~1"
if "%RUSHS%"=="" set "RUSHS=C:\Users\akeys\Desktop\bjbhkj\DCIM\DJI_001"

echo.
echo   RushCut demarre sur http://127.0.0.1:8756
echo   Dossier : %RUSHS%
echo.
echo   Laissez cette fenetre ouverte tant que vous utilisez l'application.
echo   Fermez-la (ou Ctrl+C) pour arreter.
echo.

".venv\Scripts\python.exe" -m rushcut.cli app "%RUSHS%"

if errorlevel 1 pause
