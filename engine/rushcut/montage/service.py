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
from . import lut as lut_mod
from .director import Brief, Candidate, direct
from .models import FORMATS, STYLES, Edl
from .music import Beats, analyze as analyze_music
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
               r.is_slowmo, s.reason, s.motion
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
        )
        for r in rows
    ]


def log_rush_ids(db: Db) -> set[int]:
    """Les rushs tournes en log, qui ont besoin de l'etalonnage."""
    return {
        r["id"]
        for r in db.conn.execute(
            "SELECT id FROM rushes WHERE color_profile = 'log'"
        ).fetchall()
    }


def make_edl(
    db: Db,
    *,
    name: str = "",
    style: str = "dynamique",
    duration_s: float = 30.0,
    fmt: str = "9:16",
    fps: float = 30.0,
    instruction: str = "",
    music: Path | None = None,
    slowmo: bool = True,
    titles: bool = True,
    seed: int = 0,
    director: str = "auto",
    only_approved: bool = False,
) -> tuple[Edl, str]:
    """Produit une liste de montage. Retourne (montage, réalisateur utilisé)."""
    if style not in STYLES:
        raise ValueError(f"style inconnu : {style}")
    if fmt not in FORMATS:
        raise ValueError(f"format inconnu : {fmt}")

    pool = candidates(db, only_approved=only_approved)
    if not pool:
        raise ValueError(
            "aucun segment disponible — lancez le tri, ou validez des plans en revue"
        )

    beats: Beats | None = None
    if music and Path(music).is_file():
        beats = analyze_music(Path(music))

    width, height = FORMATS[fmt]
    brief = Brief(
        name=name or db.project.root.name,
        style=style,
        target_duration_s=duration_s,
        width=width,
        height=height,
        fps=fps,
        instruction=instruction,
        music_path=str(music) if music else None,
        beats=beats,
        slowmo_enabled=slowmo,
        titles_enabled=titles,
        seed=seed,
    )
    return direct(brief, pool, prefer=director)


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
    encoder: str = "auto",
) -> RenderResult:
    """Encode un montage en MP4, avec l'etalonnage des rushs log."""
    exports = db.project.rushcut_dir / "montages"
    exports.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out or exports / f"{_slug(edl.name)}-{edl.style}-{stamp}.mp4"

    lut_path, user_supplied = lut_mod.resolve(db.project.rushcut_dir / "luts")
    result = render(
        edl,
        db.project.root,
        target,
        lut_path=lut_path,
        log_rushes=log_rush_ids(db),
        encoder=encoder,
    )

    if result.ok:
        # On garde la liste de montage a cote du fichier : elle explique le
        # resultat, et permet de le refaire a l'identique plus tard.
        sidecar = target.with_suffix(".json")
        payload = edl.to_dict()
        payload["lut"] = {
            "fichier": str(lut_path),
            "fourni_par_vous": user_supplied,
        }
        sidecar.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return result


def _slug(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_" else "-" for c in name)
    return keep.strip("-").lower() or "montage"
