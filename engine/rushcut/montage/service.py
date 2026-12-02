"""Le pont entre la base du projet et le montage automatique.

Lit les segments valides, construit la demande, appelle le realisateur, rend
le fichier. C'est ce que l'interface et la ligne de commande appellent toutes
les deux.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..db import Db
from .director import Brief, Candidate, direct
from .models import FORMATS, STYLES, Edl
from .music import Beats, analyze as analyze_music
from .prepare import prepare
from .render import RenderResult, render

Progress = Callable[[str, int, int], None]


def _noop(_l: str, _d: int, _t: int) -> None:
    return None


def candidates(db: Db, *, only_approved: bool = False) -> list[Candidate]:
    """Les segments que le montage peut utiliser.

    Un plan rejete a la main ne remonte jamais, meme si le moteur l'avait
    garde : la decision humaine prime partout.
    """
    where = "COALESCE(s.user_verdict, s.verdict) = 'keep'"
    if only_approved:
        where = "s.user_verdict = 'keep'"

    rows = db.conn.execute(
        f"""
        SELECT sg.id, sg.start_s, sg.end_s, sg.score,
               r.id AS rush_id, r.rel_path, r.camera, r.day_label, r.shot_at,
               r.is_slowmo, r.fps, r.width, r.height, r.rotation,
               {_profile_columns(db)},
               s.reason, s.motion
        FROM segments sg
        JOIN shots s  ON s.id = sg.shot_id
        JOIN rushes r ON r.id = sg.rush_id
        WHERE sg.kept = 1 AND {where}
        ORDER BY sg.score DESC
        """
    ).fetchall()

    tags: dict[int, list[str]] = {}
    for t in db.conn.execute(
        "SELECT shot_id, name FROM tags WHERE shot_id IS NOT NULL"
    ).fetchall():
        tags.setdefault(t["shot_id"], []).append(t["name"])

    return [
        Candidate(
            segment_id=r["id"],
            rush_id=r["rush_id"],
            source=r["rel_path"],
            start_s=r["start_s"],
            end_s=r["end_s"],
            score=r["score"] or 0.0,
            camera=r["camera"] or "AUTRE",
            day=r["day_label"],
            shot_at=r["shot_at"],
            is_slowmo=bool(r["is_slowmo"]),
            reason=r["reason"] or "",
            motion=r["motion"] or 0.0,
            tags=tags.get(r["id"], []),
            fps=float(r["fps"] or 0.0),
            width=int(r["width"] or 0),
            height=int(r["height"] or 0),
            profile=_effective_profile(r),
            camera_model=r["camera_model"] or "",
        )
        for r in rows
    ]


# Profils qui ne sont pas du Rec.709 « prêt à diffuser » et demandent donc une
# conversion avant tout look. "log" est l'ancien nom générique de "dlog".
LOG_PROFILES = ("log", "dlog", "dlog_m")
NON_709_PROFILES = (*LOG_PROFILES, "hlg", "pq")


def _rush_columns(db: Db) -> set[str]:
    return {r["name"] for r in db.conn.execute("PRAGMA table_info(rushes)").fetchall()}


def _profile_columns(db: Db) -> str:
    """Colonnes de profil couleur, tolérant une base créée avant leur ajout."""
    cols = _rush_columns(db)
    pick = []
    for name in ("color_profile", "user_color_profile", "camera_model"):
        pick.append(f"r.{name}" if name in cols else f"NULL AS {name}")
    return ", ".join(pick)


def _effective_profile(r) -> str:
    """Le choix manuel prime sur la détection ; "log" devient "dlog"."""
    p = (r["user_color_profile"] or r["color_profile"] or "rec709").lower()
    if p == "log":
        p = "dlog"
    return p if p in ("rec709", "dlog", "dlog_m", "hlg", "pq") else "rec709"


def log_rush_ids(db: Db) -> set[int]:
    """Les rushs tournes en log, qui ont besoin de l'etalonnage."""
    marks = ",".join(f"'{p}'" for p in LOG_PROFILES)
    return {
        r["id"]
        for r in db.conn.execute(
            f"SELECT id FROM rushes WHERE color_profile IN ({marks})"
        ).fetchall()
    }


def output_fps(pool: list[Candidate]) -> float:
    """30 i/s, sauf si les rushs sont majoritairement en 25/50/100 i/s : on
    sort alors en 25, pour ne pas dupliquer ou sauter d'images (saccades)."""
    pal = sum(1 for c in pool if c.fps and round(c.fps) % 25 == 0)
    ntsc = sum(1 for c in pool if c.fps and round(c.fps) % 25 != 0)
    return 25.0 if pal > ntsc else 30.0


def make_edl(
    db: Db,
    *,
    name: str = "",
    style: str = "dynamique",
    duration_s: float = 30.0,
    fmt: str = "9:16",
    fps: float = 0.0,
    instruction: str = "",
    music: Path | None = None,
    slowmo: bool = True,
    titles: bool = True,
    seed: int = 0,
    director: str = "auto",
    only_approved: bool = False,
    place: str = "",
    kenburns: bool = True,
    energy: float = 0.0,
    beats: Beats | None = None,
    exclude_segments: set[int] | None = None,
) -> tuple[Edl, str]:
    """Produit une liste de montage. Retourne (montage, réalisateur utilisé).

    `fps=0` choisit tout seul 30 ou 25 i/s selon les rushs. `beats` permet de
    passer une analyse déjà faite (plusieurs styles sur la même musique).
    Sans musique, le montage se cale sur un tempo virtuel et sort sans son.
    """
    styles = STYLES
    if style not in styles:
        raise ValueError(
            f"style inconnu : {style} (disponibles : {', '.join(sorted(styles))})"
        )
    if fmt not in FORMATS:
        raise ValueError(f"format inconnu : {fmt}")

    pool = candidates(db, only_approved=only_approved)
    if exclude_segments:
        pool = [c for c in pool if c.segment_id not in exclude_segments]
    if not pool:
        raise ValueError(
            "aucun segment disponible — lancez le tri, ou validez des plans en revue"
        )

    music_path = Path(music) if music and Path(music).is_file() else None
    offset = 0.0
    if music_path is not None:
        full = beats or analyze_music(music_path)
        offset = full.best_offset(duration_s)
        timeline_beats: Beats | None = full.shifted(offset)
    else:
        # Tempo virtuel : le rythme du montage reste régulier, même muet.
        timeline_beats = Beats.virtual(VIRTUAL_BPM, duration_s + 8)

    width, height = FORMATS[fmt]
    brief = Brief(
        name=name or db.project.root.name,
        style=style,
        target_duration_s=duration_s,
        width=width,
        height=height,
        fps=fps or output_fps(pool),
        instruction=instruction,
        music_path=str(music_path) if music_path else None,
        beats=timeline_beats,
        slowmo_enabled=slowmo,
        titles_enabled=titles,
        seed=seed,
        music_offset_s=offset,
        place=place,
        kenburns_enabled=kenburns,
        energy=energy,
    )
    return direct(brief, pool, prefer=director)


# Tempo d'un montage sans musique : 100 BPM, une pulsation de marche posée.
VIRTUAL_BPM = 100.0


def variants(
    db: Db, *, count: int = 3, progress: Progress = _noop, **kwargs
) -> list[tuple[Edl, str]]:
    """Plusieurs montages du meme materiau, pour avoir le choix.

    Les graines different, donc les arbitrages a qualite egale aussi : on
    obtient trois propositions reellement distinctes, pas trois fois la meme.
    """
    out = []
    for i in range(count):
        progress(f"variante {chr(65 + i)}", i + 1, count)
        kwargs["seed"] = i * 977 + 13
        out.append(make_edl(db, **kwargs))
    return out


def render_edl(
    db: Db,
    edl: Edl,
    *,
    out: Path | None = None,
    encoder: str = "libx264",
    quality: str = "rapide",
    progress: Progress = _noop,
) -> RenderResult:
    """Encode un montage en MP4 : cadrage et étalonnage plan par plan, puis
    un seul encodage. Le plan de montage JSON est écrit à côté du fichier."""
    exports = db.project.rushcut_dir / "montages"
    exports.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out or exports / f"{_slug(edl.name)}-{edl.style}-{stamp}.mp4"

    prepared = prepare(
        edl, db.project.root, db.project.rushcut_dir / "cache",
        project_luts=db.project.rushcut_dir / "luts", progress=progress,
    )
    progress("encodage", 0, 1)
    result = render(
        edl, db.project.root, target, luts=prepared.luts,
        encoder=encoder, quality=quality,
    )

    if result.ok:
        # On garde la liste de montage a cote du fichier : elle explique le
        # resultat, et permet de le refaire a l'identique plus tard.
        payload = edl.to_dict()
        payload["projet"] = str(db.project.root)
        payload["luts"] = [str(p) if p else None for p in prepared.luts]
        payload["avertissements"] = prepared.warnings
        target.with_suffix(".json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result


PREVIEW_WIDTH = 540


def preview_name(edl: Edl) -> str:
    """Nom de fichier stable d'un aperçu : même montage, même fichier."""
    import hashlib

    key = json.dumps(edl.to_dict(), sort_keys=True, ensure_ascii=False)
    return f"apercu-{hashlib.sha1(key.encode('utf-8')).hexdigest()[:16]}.mp4"


def preview_dir(db: Db) -> Path:
    return db.project.rushcut_dir / "apercus"


def render_preview(
    db: Db, edl: Edl, *, name: str | None = None, progress: Progress = _noop
) -> RenderResult:
    """Aperçu rapide d'une variante, en 540 px de large.

    Même chaîne que l'export (cadrage, couleur, finitions, musique) : ce qu'on
    voit est ce qu'on exportera, en moins fin. Le cadrage et les LUTs calculés
    ici sont mis en cache et resservent à l'export. Un aperçu déjà fait est
    réutilisé tel quel.
    """
    from dataclasses import replace

    folder = preview_dir(db)
    target = folder / (name or preview_name(edl))
    if target.is_file():
        return RenderResult(target, True, edl.duration_s, "")
    folder.mkdir(parents=True, exist_ok=True)
    # On ne garde que les derniers aperçus : ce sont des fichiers jetables.
    for old in sorted(folder.glob("apercu-*.mp4"), key=lambda p: -p.stat().st_mtime)[11:]:
        old.unlink(missing_ok=True)

    w = PREVIEW_WIDTH if edl.width > PREVIEW_WIDTH else edl.width
    h = int(round(edl.height * w / edl.width / 2)) * 2
    small = replace(edl, width=w, height=h)
    prepared = prepare(
        edl, db.project.root, db.project.rushcut_dir / "cache",
        project_luts=db.project.rushcut_dir / "luts", progress=progress,
    )
    progress("aperçu", 0, 1)
    partial = target.with_name(target.stem + ".part.mp4")
    result = render(small, db.project.root, partial, luts=prepared.luts, quality="apercu")
    if result.ok:
        partial.replace(target)
        return RenderResult(target, True, result.duration_s, result.command)
    partial.unlink(missing_ok=True)
    return result


def _slug(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_" else "-" for c in name)
    return keep.strip("-").lower() or "montage"
