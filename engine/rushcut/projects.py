"""Projets : la liste des voyages, l'import des rushs, les cartes mémoire.

L'application s'ouvre sur un écran d'accueil, comme un logiciel de montage :
les projets récents, et un bouton pour importer de nouveaux rushs. Un projet
est simplement un dossier de rushs ; RushCut y range ses données dans un
sous-dossier caché `.rushcut/`, sans jamais toucher aux vidéos.

L'import **copie** les vidéos (et les musiques) depuis une carte SD, une
caméra branchée ou un dossier, vers `Vidéos/RushCut/<nom du projet>/`. Les
originaux restent intacts sur la source ; un fichier déjà présent (même nom,
même taille) n'est pas recopié, ce qui permet de relancer un import
interrompu ou de compléter un projet avec une deuxième carte.
"""

from __future__ import annotations

import json
import os
import shutil
import string
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import VIDEO_EXTENSIONS

Progress = Callable[[str, int, int], None]

STORE = Path.home() / ".rushcut" / "projets.json"
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
# Les .LRF sont les mini-vidéos basse définition que DJI enregistre à côté de
# chaque rush : inutiles dans un projet, on ne les copie ni ne les compte.
SKIP_EXTENSIONS = {".lrf"}
IMPORT_VIDEO = VIDEO_EXTENSIONS - SKIP_EXTENSIONS
MAX_RECENTS = 30


def default_library() -> Path:
    """Où ranger les projets importés : `Vidéos/RushCut`."""
    videos = Path.home() / "Videos"
    if not videos.is_dir():
        videos = Path.home()
    return videos / "RushCut"


# ---------------------------------------------------------------------------
# Projets récents


_lock = threading.Lock()


def _load() -> list[dict]:
    try:
        data = json.loads(STORE.read_text(encoding="utf-8"))
        return [d for d in data if isinstance(d, dict) and d.get("path")]
    except (OSError, ValueError):
        return []


def _save(items: list[dict]) -> None:
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(items[:MAX_RECENTS], ensure_ascii=False, indent=2),
                   encoding="utf-8")
    tmp.replace(STORE)


def remember(path: Path) -> None:
    """Place un projet en tête des récents."""
    key = str(Path(path).resolve())
    with _lock:
        items = [d for d in _load() if d["path"] != key]
        items.insert(0, {"path": key, "opened": time.time()})
        _save(items)


def forget(path: Path) -> None:
    key = str(Path(path).resolve())
    with _lock:
        _save([d for d in _load() if d["path"] != key])


def _count_videos(folder: Path, limit: int = 5000) -> tuple[int, int]:
    """(nombre de vidéos, taille totale) — sans descendre dans `.rushcut`."""
    n, size = 0, 0
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            if Path(f).suffix.lower() in IMPORT_VIDEO:
                n += 1
                try:
                    size += (Path(dirpath) / f).stat().st_size
                except OSError:
                    pass
                if n >= limit:
                    return n, size
    return n, size


def _cover(folder: Path) -> str | None:
    """Une vignette déjà calculée pour illustrer le projet, s'il y en a une."""
    thumbs = folder / ".rushcut" / "thumbs"
    if thumbs.is_dir():
        for p in sorted(thumbs.glob("*.jpg"))[:1]:
            return str(p)
    return None


def recents() -> list[dict]:
    """Les projets récents, avec ce qu'il faut pour les afficher."""
    out = []
    for d in _load():
        p = Path(d["path"])
        exists = p.is_dir()
        n, size = _count_videos(p) if exists else (0, 0)
        out.append({
            "path": str(p),
            "name": p.name,
            "exists": exists,
            "opened": d.get("opened"),
            "videos": n,
            "sizeBytes": size,
            "analyzed": (p / ".rushcut" / "index.db").is_file(),
            "cover": _cover(p) if exists else None,
        })
    return out


# ---------------------------------------------------------------------------
# Sources d'import : cartes SD, caméras branchées


def detect_sources() -> list[dict]:
    """Les cartes mémoire et caméras branchées (un dossier DCIM à la racine).

    Sous Windows on parcourt les lettres de lecteur ; ailleurs, les points de
    montage habituels. On ne lit que la racine : rapide, et sans réveiller les
    disques réseau.
    """
    roots: list[Path] = []
    if os.name == "nt":
        roots = [Path(f"{letter}:/") for letter in string.ascii_uppercase if letter not in "AB"]
    else:
        for base in (Path("/Volumes"), Path("/media") / os.environ.get("USER", ""), Path("/mnt")):
            if base.is_dir():
                roots += [p for p in base.iterdir() if p.is_dir()]

    found = []
    for r in roots:
        try:
            dcim = r / "DCIM"
            if not dcim.is_dir():
                continue
        except OSError:
            continue
        n, size = _count_videos(dcim)
        if n == 0:
            continue
        brand = "DJI" if any(p.name.upper().startswith("DJI") for p in dcim.iterdir()) else ""
        found.append({
            "path": str(dcim),
            "label": f"{brand + ' · ' if brand else ''}carte {str(r).rstrip(chr(92)).rstrip('/')}",
            "videos": n,
            "sizeBytes": size,
        })
    return found


# ---------------------------------------------------------------------------
# Import


@dataclass
class ImportResult:
    dest: Path
    copied: int
    skipped: int
    bytes_copied: int


def _media_files(source: Path) -> list[Path]:
    files = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for f in filenames:
            ext = Path(f).suffix.lower()
            if ext in IMPORT_VIDEO or ext in AUDIO_EXTENSIONS:
                files.append(Path(dirpath) / f)
    return sorted(files)


def import_media(
    sources: list[Path], dest: Path, *, progress: Progress = lambda *_: None
) -> ImportResult:
    """Copie les vidéos et musiques des sources vers `dest`, sans écraser.

    La copie passe par un fichier temporaire renommé à la fin : un import
    interrompu ne laisse jamais une vidéo tronquée qui passerait pour complète.
    """
    dest.mkdir(parents=True, exist_ok=True)
    files = [f for s in sources for f in _media_files(Path(s))]
    total = sum(f.stat().st_size for f in files) or 1
    copied = skipped = done_bytes = 0
    for i, f in enumerate(files, 1):
        target = dest / f.name
        size = f.stat().st_size
        if target.exists():
            if target.stat().st_size == size:
                skipped += 1
                done_bytes += size
                progress(f"déjà là : {f.name}", int(done_bytes * 1000 / total), 1000)
                continue
            # Même nom, contenu différent (deux cartes qui repartent à 0001) :
            # on garde les deux, en suffixant le nouveau.
            target = dest / f"{f.stem}_{i}{f.suffix}"
        progress(f"copie {i}/{len(files)} : {f.name}", int(done_bytes * 1000 / total), 1000)
        tmp = target.with_name(target.name + ".part")
        shutil.copy2(f, tmp)
        tmp.replace(target)
        copied += 1
        done_bytes += size
        progress(f"copie {i}/{len(files)} : {f.name}", int(done_bytes * 1000 / total), 1000)
    return ImportResult(dest, copied, skipped, done_bytes)


# ---------------------------------------------------------------------------
# Fenêtre de choix de dossier (sur la machine qui fait tourner RushCut)

_dialog_lock = threading.Lock()


def pick_folder(title: str = "Choisissez un dossier", initial: str | None = None) -> str | None:
    """Ouvre la fenêtre Windows/macOS de choix de dossier et renvoie le chemin.

    Le serveur tourne sur le même ordinateur que l'interface : c'est donc
    bien la fenêtre native de l'utilisateur qui s'ouvre, au premier plan.
    """
    import tkinter as tk
    from tkinter import filedialog

    with _dialog_lock:
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        root.update()
        chosen = filedialog.askdirectory(
            parent=root, title=title, mustexist=True,
            initialdir=initial if initial and Path(initial).is_dir() else str(Path.home()),
        )
        root.destroy()
    return str(Path(chosen)) if chosen else None
