"""RushCut en application de bureau : une vraie fenêtre, pas un onglet.

Le moteur (serveur local) et l'interface tournent dans le même processus :
on démarre le serveur dans un fil d'exécution, puis on ouvre l'interface dans
une fenêtre native (WebView2, le moteur d'Edge intégré à Windows 11). Fermer
la fenêtre arrête tout — pas de console noire à laisser ouverte.

Lancé sans console (`pythonw`), les messages vont dans
`~/.rushcut/rushcut.log`, utile en cas de souci.

Si RushCut tourne déjà, une deuxième fenêtre s'ouvre sur la même session
au lieu de démarrer un second moteur.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

LOG = Path.home() / ".rushcut" / "rushcut.log"
ICON = Path(__file__).resolve().parents[1] / "assets" / "rushcut.ico"
APP_ID = "RushCut.Montage.1"
UI_INDEX = Path(__file__).resolve().parents[2] / "ui" / "dist" / "index.html"


def _redirect_output() -> None:
    """Sous pythonw, il n'y a pas de console : stdout/stderr valent None et
    la moindre écriture planterait. On les envoie dans un fichier journal."""
    if sys.stdout is None or sys.stderr is None:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        stream = open(LOG, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        stream.write(f"\n--- RushCut {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream


def _is_rushcut(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects", timeout=0.8) as r:
            return "recents" in json.loads(r.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return False


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _start_server(port: int, root: Path | None) -> None:
    import uvicorn

    from .server import create_app

    config = uvicorn.Config(
        create_app(root), host="127.0.0.1", port=port, log_level="warning",
        log_config=None,  # pas de configuration console : rien à afficher
    )
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):  # jusqu'à 10 s
        if _is_rushcut(port):
            return
        time.sleep(0.1)
    raise RuntimeError("le moteur RushCut n'a pas démarré (voir ~/.rushcut/rushcut.log)")


def _set_app_id() -> None:
    """Icône et regroupement propres dans la barre des tâches (pas « Python »)."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except Exception:  # noqa: BLE001
            pass


def _apply_icon(window) -> None:
    """Pose l'icône RushCut sur la fenêtre (WinForms sous Windows)."""
    if os.name != "nt" or not ICON.is_file():
        return
    try:
        import clr  # fourni par pythonnet, dépendance de pywebview sous Windows

        clr.AddReference("System.Drawing")
        from System import Action  # type: ignore[import-not-found]
        from System.Drawing import Icon  # type: ignore[import-not-found]

        form = window.native
        icon = Icon(str(ICON))

        def set_icon() -> None:
            form.Icon = icon

        # WinForms n'accepte de modifier une fenêtre que depuis son propre fil.
        form.Invoke(Action(set_icon))
    except Exception as exc:  # noqa: BLE001 - l'icône est un confort
        print(f"icône non appliquée : {exc}")


def run(root: Path | None = None, port: int = 8756) -> None:
    """Ouvre RushCut dans sa fenêtre. Bloque jusqu'à la fermeture."""
    _redirect_output()
    _set_app_id()
    import webview

    started_here = False
    url = None
    for p in range(port, port + 10):
        if _is_rushcut(p):
            url = f"http://127.0.0.1:{p}"
            break
        if _port_free(p):
            _start_server(p, root)
            started_here = True
            url = f"http://127.0.0.1:{p}"
            break
    if url is None:
        raise RuntimeError("aucun port libre entre 8756 et 8765")

    # Adresse propre à chaque version de l'interface : une fenêtre qui aurait
    # gardé une ancienne page en cache charge forcément la nouvelle.
    built = UI_INDEX.stat().st_mtime_ns if UI_INDEX.is_file() else 0
    url = f"{url}/?v={built}"

    window = webview.create_window(
        "RushCut", url, width=1440, height=900, min_size=(1100, 700),
        background_color="#121316", text_select=True, maximized=True,
    )
    window.events.shown += lambda: _apply_icon(window)
    webview.start(private_mode=False)

    if started_here:
        # La fenêtre est fermée : on arrête le moteur avec elle. Une tâche en
        # cours (rendu, import) serait interrompue — l'interface le signale.
        os._exit(0)
