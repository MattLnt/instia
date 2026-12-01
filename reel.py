"""Point d'entrée court : `python reel.py rushes/lisbonne --music m.mp3 --style moody`.

Équivaut à `rushcut reel ...`. Utilise l'environnement Python du moteur
(engine/.venv) s'il existe, pour que la commande marche sans activer quoi que
ce soit.

Exemples :
    python reel.py rushes/lisbonne --music musique.mp3 --style moody --duree 20 --titre "Lisbonne"
    python reel.py rushes/lisbonne --style all --dry-run
    python reel.py rendu exports/lisbonne_moody_2026-05-02.json
    python reel.py remplacer exports/lisbonne_moody_2026-05-02.json 3
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENGINE = ROOT / "engine"
VENV_PY = ENGINE / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")

# Sous-commandes passées telles quelles ; sinon, c'est un `reel` sur un dossier.
SUBCOMMANDS = {
    "reel", "rendu", "remplacer", "styles", "presets", "installer", "demo-test",
    "tri", "revue", "app", "index", "analyse", "plan", "apercu", "export",
}


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        args = ["--help"] if not args else args
    elif args[0] not in SUBCOMMANDS:
        args = ["reel", *args]

    python = str(VENV_PY) if VENV_PY.is_file() else sys.executable
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    env["PYTHONPATH"] = str(ENGINE) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.call([python, "-m", "rushcut.cli", *args], env=env)


if __name__ == "__main__":
    raise SystemExit(main())
