"""Serveur local : expose le moteur de tri a l'interface.

Tourne sur la machine, lit les rushs la ou ils sont, ne sort rien sur le
reseau. L'interface React consomme cette API et sert les memes donnees que la
ligne de commande — c'est la meme base SQLite, pas une copie.

Deux points qui meritent une explication :

  * Les proxys sont generes a la demande. Les rushs sont en HEVC 4K 10 bits,
    qu'aucun navigateur ne lit de maniere fiable ; le proxy H.264 720p, lui,
    se lit partout. Le generer au premier clic sur un rush evite d'attendre
    une heure et demie avant de pouvoir regarder quoi que ce soit.
  * Les requetes de lecture video honorent l'en-tete Range. Sans ca, impossible
    de se deplacer dans un plan : le navigateur rechargerait tout le fichier.
"""

from __future__ import annotations

import json
import mimetypes
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import SEVERITIES, Settings
from . import projects
from .db import Db, open_project
from .ffmpeg import encoder_diagnostic, extract_thumbnail, make_proxy
from .montage import service as montage_service
from .montage.director import ClaudeDirector, pick_director
from .montage.models import FORMATS, STYLES, TRANSITIONS, Edl
from .pipeline import (
    analyze,
    build_proxies,
    build_shot_thumbnails,
    export_segments,
    mark_duplicates,
    needs_sort,
    run_all,
    scan,
)

# Extensions audio proposees comme musique de montage.
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}


def _musics(root: Path) -> list[Path]:
    """Musiques disponibles : a la racine du projet ou dans .rushcut/musique/."""
    found = [p for p in root.glob("*") if p.suffix.lower() in AUDIO_EXTENSIONS]
    folder = root / ".rushcut" / "musique"
    if folder.is_dir():
        found += [p for p in folder.glob("*") if p.suffix.lower() in AUDIO_EXTENSIONS]
    return sorted(found)

CHUNK = 512 * 1024
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")


# ---------------------------------------------------------------------------
# Etat du serveur


@dataclass
class Job:
    """Une tache longue en cours (analyse, proxys), suivie par l'interface."""

    stage: str = ""
    label: str = ""
    done: int = 0
    total: int = 0
    running: bool = False
    error: str | None = None
    finished: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "label": self.label,
            "done": self.done,
            "total": self.total,
            "running": self.running,
            "error": self.error,
            "finished": self.finished,
        }


@dataclass
class State:
    # None tant qu'aucun projet n'est ouvert : l'interface affiche l'accueil.
    root: Path | None
    job: Job = field(default_factory=Job)
    lock: threading.Lock = field(default_factory=threading.Lock)
    # Un verrou par rush : deux onglets qui demandent le meme proxy ne doivent
    # pas lancer deux encodages concurrents sur le meme fichier.
    proxy_locks: dict[int, threading.Lock] = field(default_factory=dict)
    # La grille de revue demande ses vignettes toutes en meme temps. Sans
    # plafond, le navigateur ferait naitre trente ffmpeg d'un coup sur des
    # fichiers 4K : la machine s'ecroule et rien ne s'affiche plus vite.
    thumb_slots: threading.Semaphore = field(
        default_factory=lambda: threading.Semaphore(3)
    )
    # Nom de fichier de l'aperçu de chaque variante, figé à sa création :
    # la préparation complète ensuite le plan (cadrage), son empreinte change.
    preview_names: list[str] = field(default_factory=list)
    # Les propositions de montage en cours : du texte, jamais de video.
    variants: list = field(default_factory=list)
    last_render: Path | None = None

    def db(self) -> Db:
        if self.root is None:
            raise HTTPException(409, "aucun projet ouvert")
        return open_project(self.root)

    def proxy_lock(self, rush_id: int) -> threading.Lock:
        with self.lock:
            return self.proxy_locks.setdefault(rush_id, threading.Lock())


# ---------------------------------------------------------------------------
# Serialisation


def _rush_dict(row, shot_count: int = 0, segment_count: int = 0) -> dict[str, Any]:
    return {
        "id": row["id"],
        "filename": row["filename"],
        "relPath": row["rel_path"],
        "duration": row["duration_s"],
        "width": row["width"],
        "height": row["height"],
        "fps": row["fps"],
        "codec": row["codec"],
        "bitDepth": row["bit_depth"],
        "colorProfile": row["color_profile"],
        "camera": row["camera"] or "AUTRE",
        "shotAt": row["shot_at"],
        "day": row["day_label"],
        "isSlowmo": bool(row["is_slowmo"]),
        "status": row["status"],
        "error": row["error"],
        "hasProxy": bool(row["proxy_rel"]),
        "hasThumb": bool(row["thumb_rel"]),
        "userVerdict": row["user_verdict"],
        "userRating": row["user_rating"],
        "shots": shot_count,
        "segments": segment_count,
        "sizeBytes": row["size_bytes"],
    }


def _shot_dict(row) -> dict[str, Any]:
    keys = row.keys()
    return {
        "id": row["id"],
        "rushId": row["rush_id"],
        "idx": row["idx"],
        "start": row["start_s"],
        "end": row["end_s"],
        "sharpness": row["sharpness"],
        "stability": row["stability"],
        "exposure": row["exposure"],
        "composition": row["composition"],
        "motion": row["motion"],
        "score": row["score"],
        "verdict": row["verdict"],
        "userVerdict": row["user_verdict"],
        "userRating": row["user_rating"],
        "reason": row["reason"],
        "why": row["why"],
        "dupOf": row["dup_of"],
        "flags": json.loads(row["flags"] or "[]"),
        "filename": row["filename"] if "filename" in keys else None,
        "camera": row["camera"] if "camera" in keys else None,
        "isSlowmo": bool(row["is_slowmo"]) if "is_slowmo" in keys else False,
        "shotAt": row["shot_at"] if "shot_at" in keys else None,
    }


# ---------------------------------------------------------------------------
# Lecture video avec support des sauts


def _ranged_file(path: Path, request: Request) -> Response:
    """Sert un fichier en honorant l'en-tete Range (indispensable pour seeker)."""
    if not path.is_file():
        raise HTTPException(404, "fichier introuvable")
    size = path.stat().st_size
    media_type = mimetypes.guess_type(path.name)[0] or "video/mp4"
    header = request.headers.get("range")

    if not header:
        return FileResponse(
            path,
            media_type=media_type,
            headers={"accept-ranges": "bytes", "cache-control": "no-cache"},
        )

    match = _RANGE.match(header)
    if not match:
        raise HTTPException(416, "en-tete Range invalide")
    raw_start, raw_end = match.groups()
    start = int(raw_start) if raw_start else 0
    end = int(raw_end) if raw_end else size - 1
    start = max(0, min(start, size - 1))
    end = max(start, min(end, size - 1))
    length = end - start + 1

    def stream() -> Iterator[bytes]:
        with path.open("rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                data = fh.read(min(CHUNK, left))
                if not data:
                    break
                left -= len(data)
                yield data

    return StreamingResponse(
        stream(),
        status_code=206,
        media_type=media_type,
        headers={
            "content-range": f"bytes {start}-{end}/{size}",
            "accept-ranges": "bytes",
            "content-length": str(length),
            "cache-control": "no-cache",
        },
    )


# ---------------------------------------------------------------------------


def create_app(root: Path | None = None) -> FastAPI:
    state = State(root=Path(root).expanduser().resolve() if root else None)
    if state.root is not None:
        projects.remember(state.root)
    app = FastAPI(title="RushCut", docs_url=None, redoc_url=None)

    # -- taches longues ----------------------------------------------------
    def run_job(stage: str, fn) -> None:
        def progress(label: str, done: int, total: int) -> None:
            state.job.label = label
            state.job.done = done
            state.job.total = total

        def worker() -> None:
            try:
                with state.db() as db:
                    fn(db, progress)
            except Exception as exc:  # noqa: BLE001 - remonte tel quel a l'interface
                state.job.error = str(exc)
            finally:
                state.job.running = False
                state.job.finished = True

        if state.job.running:
            raise HTTPException(409, "une tache est deja en cours")
        state.job = Job(stage=stage, running=True, label="demarrage")
        threading.Thread(target=worker, daemon=True).start()

    # -- projets (accueil) -------------------------------------------------
    def _open(path: Path) -> None:
        if state.job.running:
            raise HTTPException(409, "un traitement est en cours : attendez la fin")
        if not path.is_dir():
            raise HTTPException(404, f"dossier introuvable : {path}")
        state.root = path.resolve()
        state.variants = []
        state.last_render = None
        state.job = Job()
        projects.remember(state.root)

    @app.get("/api/projects")
    def list_projects() -> dict[str, Any]:
        return {
            "current": str(state.root) if state.root else None,
            "recents": projects.recents(),
            "library": str(projects.default_library()),
        }

    @app.get("/api/projects/cover")
    def project_cover(path: str) -> Response:
        """Vignette d'un projet récent — uniquement dans ses `.rushcut/thumbs`."""
        allowed = {d["path"] for d in projects.recents()}
        if path not in allowed:
            raise HTTPException(404, "projet inconnu")
        cover = projects._cover(Path(path))
        if not cover:
            raise HTTPException(404, "pas de vignette")
        return FileResponse(cover, media_type="image/jpeg")

    @app.get("/api/projects/sources")
    def import_sources() -> list[dict[str, Any]]:
        """Cartes SD et caméras branchées (dossier DCIM)."""
        return projects.detect_sources()

    @app.post("/api/projects/open")
    async def open_folder(request: Request) -> dict[str, Any]:
        body = await request.json()
        _open(Path(str(body.get("path") or "")))
        # Nouvelles vidéos (ou dossier jamais trié) : on lance le tri tout de
        # suite, sinon la bibliothèque resterait vide.
        with state.db() as db:
            sorting = needs_sort(db)
        if sorting:
            run_job("tri", _sort_all)
        return {"current": str(state.root), "sorting": sorting}

    @app.post("/api/projects/close")
    def close_project() -> dict[str, Any]:
        if state.job.running:
            raise HTTPException(409, "un traitement est en cours : attendez la fin")
        state.root = None
        state.variants = []
        return {"current": None}

    @app.post("/api/projects/forget")
    async def forget_project(request: Request) -> dict[str, Any]:
        body = await request.json()
        projects.forget(Path(str(body.get("path") or "")))
        return {"ok": True}

    @app.post("/api/dialog/folder")
    async def dialog_folder(request: Request) -> dict[str, Any]:
        """Fenêtre native de choix de dossier, sur ce même ordinateur."""
        body = await request.json() if await request.body() else {}
        import asyncio

        path = await asyncio.to_thread(
            projects.pick_folder,
            str(body.get("title") or "Choisissez un dossier"),
            body.get("initial"),
        )
        return {"path": path}

    @app.post("/api/projects/import")
    async def import_project(request: Request) -> dict[str, Any]:
        """Copie les rushs des sources dans un nouveau projet, l'ouvre, et
        enchaîne le tri automatique — tout en une seule tâche suivie."""
        body = await request.json()
        sources = [Path(s) for s in body.get("sources") or [] if s]
        name = str(body.get("name") or "").strip()
        if not sources or not all(s.is_dir() for s in sources):
            raise HTTPException(400, "choisissez au moins un dossier source existant")
        if not name:
            raise HTTPException(400, "donnez un nom au projet (ex. « Marrakech »)")
        safe = "".join(c for c in name if c not in '<>:"/\\|?*').strip(" .")
        dest = Path(str(body.get("dest") or "")) if body.get("dest") else (
            projects.default_library() / safe
        )
        if state.job.running:
            raise HTTPException(409, "une tâche est déjà en cours")

        def progress(label: str, done: int, total: int) -> None:
            state.job.label, state.job.done, state.job.total = label, done, total

        def worker() -> None:
            try:
                res = projects.import_media(sources, dest, progress=progress)
                state.root = dest.resolve()
                state.variants = []
                projects.remember(state.root)
                state.job.stage = "tri"
                progress(f"{res.copied} fichiers copiés — tri en cours", 0, 1)
                with state.db() as db:
                    run_all(db, with_proxies=False, progress=progress)
            except Exception as exc:  # noqa: BLE001
                state.job.error = str(exc)
            finally:
                state.job.running = False
                state.job.finished = True

        state.job = Job(stage="import", running=True, label="préparation")
        threading.Thread(target=worker, daemon=True).start()
        return {"dest": str(dest), "job": state.job.as_dict()}

    # -- projet ------------------------------------------------------------
    @app.get("/api/project")
    def get_project() -> dict[str, Any]:
        with state.db() as db:
            counts = db.counts()
            useful = db.conn.execute(
                "SELECT COALESCE(SUM(end_s - start_s), 0) t FROM segments WHERE kept=1"
            ).fetchone()["t"]
            total_bytes = db.conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) t FROM rushes"
            ).fetchone()["t"]
            days = [
                {"label": r["day_label"], "count": r["n"], "date": r["d"]}
                for r in db.conn.execute(
                    "SELECT day_label, substr(shot_at,1,10) d, COUNT(*) n FROM rushes "
                    "WHERE day_label IS NOT NULL GROUP BY day_label ORDER BY d"
                ).fetchall()
            ]
            cameras = [
                {"name": r["camera"] or "AUTRE", "count": r["n"]}
                for r in db.conn.execute(
                    "SELECT camera, COUNT(*) n FROM rushes GROUP BY camera ORDER BY n DESC"
                ).fetchall()
            ]
            slowmo = db.conn.execute(
                "SELECT COUNT(*) n FROM rushes WHERE is_slowmo=1"
            ).fetchone()["n"]
            return {
                "root": str(state.root),
                "name": state.root.name,
                "counts": counts,
                "usefulSeconds": useful,
                "totalBytes": total_bytes,
                "days": days,
                "cameras": cameras,
                "slowmoCount": slowmo,
                "settings": json.loads(db.settings().to_json()),
                "severities": [
                    {"name": s.name, "label": s.label, "hint": s.hint}
                    for s in SEVERITIES.values()
                ],
                "encoder": encoder_diagnostic(),
            }

    @app.post("/api/settings")
    async def post_settings(request: Request) -> dict[str, Any]:
        payload = await request.json()
        with state.db() as db:
            settings = db.settings()
            for key, value in payload.items():
                if hasattr(settings, key) and key != "weights":
                    setattr(settings, key, value)
            db.save_settings(settings)
            return json.loads(settings.to_json())

    # -- rushs -------------------------------------------------------------
    @app.get("/api/rushes")
    def get_rushes() -> list[dict[str, Any]]:
        with state.db() as db:
            shots = {
                r["rush_id"]: r["n"]
                for r in db.conn.execute(
                    "SELECT rush_id, COUNT(*) n FROM shots GROUP BY rush_id"
                ).fetchall()
            }
            segs = {
                r["rush_id"]: r["n"]
                for r in db.conn.execute(
                    "SELECT rush_id, COUNT(*) n FROM segments WHERE kept=1 "
                    "GROUP BY rush_id"
                ).fetchall()
            }
            return [
                _rush_dict(r, shots.get(r["id"], 0), segs.get(r["id"], 0))
                for r in db.rushes()
            ]

    @app.get("/api/rushes/{rush_id}")
    def get_rush(rush_id: int) -> dict[str, Any]:
        with state.db() as db:
            row = db.rush(rush_id)
            if row is None:
                raise HTTPException(404, "rush inconnu")
            shots = [_shot_dict(s) for s in db.shots(rush_id)]
            segments = [
                {
                    "id": s["id"],
                    "shotId": s["shot_id"],
                    "start": s["start_s"],
                    "end": s["end_s"],
                    "score": s["score"],
                    "kept": bool(s["kept"]),
                }
                for s in db.conn.execute(
                    "SELECT * FROM segments WHERE rush_id=? ORDER BY start_s",
                    (rush_id,),
                ).fetchall()
            ]
            return {
                **_rush_dict(row, len(shots), sum(1 for s in segments if s["kept"])),
                "shotList": shots,
                "segmentList": segments,
            }

    @app.post("/api/rushes/{rush_id}/mark")
    async def mark_rush(rush_id: int, request: Request) -> dict[str, Any]:
        payload = await request.json()
        fields = {
            k: payload[k]
            for k in ("user_verdict", "user_rating")
            if k in payload
        }
        with state.db() as db:
            db.update_rush(rush_id, **fields)
            return _rush_dict(db.rush(rush_id))

    # -- plans -------------------------------------------------------------
    @app.get("/api/shots")
    def get_shots() -> list[dict[str, Any]]:
        with state.db() as db:
            rows = db.shots()
            segs: dict[int, list[dict[str, Any]]] = {}
            for s in db.conn.execute(
                "SELECT * FROM segments ORDER BY start_s"
            ).fetchall():
                segs.setdefault(s["shot_id"], []).append(
                    {
                        "id": s["id"],
                        "start": s["start_s"],
                        "end": s["end_s"],
                        "kept": bool(s["kept"]),
                    }
                )
            out = []
            for r in rows:
                d = _shot_dict(r)
                d["segmentList"] = segs.get(r["id"], [])
                out.append(d)
            return out

    @app.post("/api/shots/{shot_id}/mark")
    async def mark_shot(shot_id: int, request: Request) -> dict[str, Any]:
        payload = await request.json()
        fields = {
            k: payload[k] for k in ("user_verdict", "user_rating") if k in payload
        }
        with state.db() as db:
            db.update_shot(shot_id, **fields)
            db.conn.commit()
            row = db.conn.execute(
                "SELECT s.*, r.filename, r.shot_at, r.camera, r.is_slowmo, r.fps "
                "FROM shots s JOIN rushes r ON r.id=s.rush_id WHERE s.id=?",
                (shot_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "plan inconnu")
            return _shot_dict(row)

    @app.post("/api/shots/accept-all")
    def accept_all() -> dict[str, int]:
        """Valide d'un coup toutes les decisions du moteur non encore tranchees."""
        with state.db() as db:
            cur = db.conn.execute(
                "UPDATE shots SET user_verdict = verdict WHERE user_verdict IS NULL"
            )
            db.conn.commit()
            return {"validated": cur.rowcount}

    # -- medias ------------------------------------------------------------
    @app.get("/api/thumb/{rush_id}")
    def get_thumb(rush_id: int):
        with state.db() as db:
            row = db.rush(rush_id)
            if row is None or not row["thumb_rel"]:
                raise HTTPException(404, "pas de vignette")
            path = db.project.thumb_dir / row["thumb_rel"]
        if not path.is_file():
            raise HTTPException(404, "vignette absente du disque")
        return FileResponse(path, media_type="image/jpeg",
                            headers={"cache-control": "max-age=86400"})

    @app.get("/api/shot-thumb/{shot_id}")
    def get_shot_thumb(shot_id: int):
        """Vignette propre a un plan, extraite au debut du segment retenu.

        Generee a la demande et mise en cache : l'ecran de revue montre ainsi
        ce que le moteur a reellement choisi, et non la premiere image du
        fichier, qui serait identique pour tous les plans d'un meme rush.
        """
        with state.db() as db:
            row = db.conn.execute(
                "SELECT s.id, s.start_s, s.end_s, r.rel_path, r.id AS rush_id "
                "FROM shots s JOIN rushes r ON r.id = s.rush_id WHERE s.id=?",
                (shot_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "plan inconnu")
            seg = db.conn.execute(
                "SELECT start_s FROM segments WHERE shot_id=? AND kept=1 "
                "ORDER BY start_s LIMIT 1",
                (shot_id,),
            ).fetchone()
            thumb_dir = db.project.thumb_dir
            rush = db.rush(row["rush_id"])
            proxy = (
                db.project.proxy_dir / rush["proxy_rel"] if rush["proxy_rel"] else None
            )
            # Chercher une image dans un proxy 720p est bien plus rapide que
            # dans le source 4K HEVC, pour un resultat identique a l'ecran.
            src = (
                proxy
                if proxy and proxy.is_file()
                else db.project.root / row["rel_path"]
            )

        dest = thumb_dir / f"shot-{shot_id}.jpg"
        if not dest.is_file():
            # Au milieu du segment retenu s'il y en a un, sinon au milieu du
            # plan : dans les deux cas, une image representative.
            at = (
                seg["start_s"] + 1.0
                if seg
                else row["start_s"] + (row["end_s"] - row["start_s"]) / 2
            )
            with state.thumb_slots, state.proxy_lock(-shot_id):
                if not dest.is_file():
                    extract_thumbnail(src, dest, at_s=at, height=360)
        if not dest.is_file():
            raise HTTPException(404, "vignette indisponible")
        return FileResponse(
            dest, media_type="image/jpeg", headers={"cache-control": "max-age=86400"}
        )

    @app.get("/api/media/{rush_id}")
    def get_media(rush_id: int, request: Request):
        """Sert le proxy du rush, en le generant au premier appel si besoin.

        On ne sert jamais le fichier source : il est en HEVC 10 bits, que les
        navigateurs ne lisent pas de facon fiable.
        """
        with state.db() as db:
            row = db.rush(rush_id)
            if row is None:
                raise HTTPException(404, "rush inconnu")
            settings = db.settings()
            proxy_dir = db.project.proxy_dir
            src = db.project.root / row["rel_path"]
            rel = row["proxy_rel"] or f"{rush_id}.mp4"
            dest = proxy_dir / rel

        if not dest.is_file():
            with state.proxy_lock(rush_id):
                if not dest.is_file():
                    ok = make_proxy(
                        src,
                        dest,
                        height=settings.proxy_height,
                        encoder=settings.proxy_encoder,
                        crf=settings.proxy_crf,
                    )
                    if not ok:
                        raise HTTPException(500, "impossible de generer le proxy")
            with state.db() as db:
                db.update_rush(rush_id, proxy_rel=rel)

        return _ranged_file(dest, request)

    # -- traitements -------------------------------------------------------
    def _sort_all(db, p) -> None:
        scan(db, progress=p)
        analyze(db, progress=p)
        mark_duplicates(db, progress=p)
        build_shot_thumbnails(db, progress=p)

    @app.post("/api/run/{stage}")
    def post_run(stage: str, force: bool = False, limit: int | None = None):
        stages = {
            "scan": lambda db, p: scan(db, progress=p),
            "analyze": lambda db, p: analyze(db, force=force, limit=limit, progress=p),
            "dedupe": lambda db, p: mark_duplicates(db, progress=p),
            "proxies": lambda db, p: build_proxies(db, force=force, progress=p),
            "thumbs": lambda db, p: build_shot_thumbnails(db, force=force, progress=p),
            "all": lambda db, p: (
                scan(db, progress=p),
                analyze(db, force=force, limit=limit, progress=p),
                mark_duplicates(db, progress=p),
                # Les vignettes de plans closent le tri : sans elles, l'ecran
                # de revue devrait les fabriquer une par une a l'affichage.
                build_shot_thumbnails(db, progress=p),
            ),
        }
        if stage not in stages:
            raise HTTPException(400, f"etape inconnue : {stage}")
        run_job(stage, stages[stage])
        return state.job.as_dict()

    @app.get("/api/job")
    def get_job() -> dict[str, Any]:
        return state.job.as_dict()

    @app.post("/api/export")
    def post_export() -> dict[str, Any]:
        with state.db() as db:
            path = export_segments(db, db.project.rushcut_dir / "segments.json")
            data = json.loads(path.read_text(encoding="utf-8"))
            return {
                "path": str(path),
                "count": len(data["segments"]),
                "seconds": sum(s["duree_s"] for s in data["segments"]),
            }

    # -- montage automatique -----------------------------------------------
    @app.get("/api/montage/options")
    def montage_options() -> dict[str, Any]:
        _, why = pick_director("auto")
        with state.db() as db:
            pool = montage_service.candidates(db)
            approved = montage_service.candidates(db, only_approved=True)
        return {
            "styles": [
                {"name": k, "label": v["label"], "desc": v["desc"]}
                for k, v in STYLES.items()
            ],
            "formats": list(FORMATS),
            "transitions": list(TRANSITIONS),
            "director": why,
            "claudeAvailable": ClaudeDirector.available(),
            "available": len(pool),
            "approved": len(approved),
            "musics": [
                {"name": p.name, "path": str(p)}
                for p in _musics(state.root)
            ],
        }

    @app.post("/api/montage/variants")
    async def montage_variants(request: Request) -> dict[str, Any]:
        """Produit plusieurs propositions de montage. Aucun encodage ici :
        c'est du texte, donc c'est immediat et on peut comparer avant de
        lancer un rendu qui, lui, prend des minutes."""
        body = await request.json()
        count = int(body.pop("count", 3))
        music = body.pop("music", None)
        kwargs = {
            k: body[k]
            for k in (
                "name", "style", "duration_s", "fmt", "fps", "instruction",
                "slowmo", "titles", "director", "only_approved",
            )
            if k in body
        }
        if music:
            kwargs["music"] = Path(music)
        try:
            with state.db() as db:
                made = montage_service.variants(db, count=count, **kwargs)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

        state.variants = [edl for edl, _ in made]
        state.preview_names = [montage_service.preview_name(edl) for edl in state.variants]
        return {
            "director": made[0][1] if made else "",
            "variants": [
                {
                    "index": i,
                    "name": f"Variante {chr(65 + i)}",
                    "note": edl.note,
                    "clips": len(edl.clips),
                    "duration": round(edl.duration_s, 2),
                    "edl": edl.to_dict(),
                }
                for i, (edl, _) in enumerate(made)
            ],
        }

    @app.post("/api/montage/render")
    async def montage_render(request: Request) -> dict[str, Any]:
        body = await request.json()
        index = int(body.get("index", 0))
        edl_data = body.get("edl")

        if edl_data:
            edl = Edl.from_dict(edl_data)
        elif 0 <= index < len(state.variants):
            edl = state.variants[index]
        else:
            raise HTTPException(400, "aucun montage à rendre")

        problems = edl.validate()
        if problems:
            raise HTTPException(400, "; ".join(problems))

        def job(db: Db, progress) -> None:
            progress(f"{len(edl.clips)} plans", 0, 1)
            result = montage_service.render_edl(db, edl, progress=progress)
            if not result.ok:
                raise RuntimeError(result.error or "le rendu a échoué")
            state.last_render = result.path
            progress(result.path.name, 1, 1)

        run_job("montage", job)
        return state.job.as_dict()

    @app.post("/api/montage/preview")
    async def montage_preview(request: Request) -> dict[str, Any]:
        """Aperçu basse définition d'une variante, pour la regarder avant de
        l'exporter. Immédiat s'il existe déjà, sinon tâche « apercu »."""
        body = await request.json()
        index = int(body.get("index", 0))
        if not 0 <= index < len(state.variants):
            raise HTTPException(400, "variante inconnue : régénérez les variantes")
        edl = state.variants[index]
        name = state.preview_names[index]
        with state.db() as db:
            ready = (montage_service.preview_dir(db) / name).is_file()
        if ready:
            return {"name": name, "ready": True}

        def job(db: Db, progress) -> None:
            result = montage_service.render_preview(db, edl, name=name, progress=progress)
            if not result.ok:
                raise RuntimeError(result.error or "l'aperçu a échoué")
            progress(f"aperçu prêt — variante {chr(65 + index)}", 1, 1)

        run_job("apercu", job)
        return {"name": name, "ready": False}

    @app.get("/api/montage/preview/{name}")
    def montage_preview_file(name: str, request: Request):
        if "/" in name or "\\" in name or ".." in name or not name.startswith("apercu-"):
            raise HTTPException(400, "nom de fichier invalide")
        if state.root is None:
            raise HTTPException(404, "aucun projet ouvert")
        path = state.root / ".rushcut" / "apercus" / name
        if not path.is_file():
            raise HTTPException(404, "aperçu pas encore prêt")
        return _ranged_file(path, request)

    @app.get("/api/montage/outputs")
    def montage_outputs() -> list[dict[str, Any]]:
        if state.root is None:
            return []
        folder = state.root / ".rushcut" / "montages"
        if not folder.is_dir():
            return []
        return [
            {
                "name": p.name,
                "sizeBytes": p.stat().st_size,
                "modified": p.stat().st_mtime,
            }
            for p in sorted(
                folder.glob("*.mp4"), key=lambda p: -p.stat().st_mtime
            )
        ]

    @app.get("/api/montage/video/{name}")
    def montage_video(name: str, request: Request):
        # On refuse tout chemin : seul un nom de fichier du dossier montages
        # est servi, sinon l'API deviendrait un lecteur de disque.
        if "/" in name or "\\" in name or ".." in name:
            raise HTTPException(400, "nom de fichier invalide")
        if state.root is None:
            raise HTTPException(404, "aucun projet ouvert")
        path = state.root / ".rushcut" / "montages" / name
        return _ranged_file(path, request)

    # -- interface ---------------------------------------------------------
    @app.middleware("http")
    async def no_stale_ui(request: Request, call_next):
        """La fenêtre de l'application garde un cache entre deux lancements :
        sans consigne, elle resservait une ancienne interface après une mise à
        jour. La page est donc toujours revalidée ; les fichiers `assets/`,
        dont le nom change à chaque version, peuvent rester en cache."""
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/assets/"):
            response.headers["cache-control"] = "public, max-age=31536000, immutable"
        elif not path.startswith("/api/"):
            response.headers["cache-control"] = "no-cache"
        return response

    ui_dist = Path(__file__).resolve().parent.parent.parent / "ui" / "dist"
    if ui_dist.is_dir():
        app.mount("/", StaticFiles(directory=ui_dist, html=True), name="ui")
    else:
        @app.get("/")
        def missing_ui() -> JSONResponse:
            return JSONResponse(
                {
                    "erreur": "interface non construite",
                    "marche_a_suivre": "cd ui && npm install && npm run build",
                },
                status_code=503,
            )

    return app
