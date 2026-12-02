"""Orchestration du tri : indexation, analyse, doublons, proxys.

Chaque etape est independante et relancable. Si l'analyse est interrompue a
mi-parcours, la relancer reprend exactement la ou elle s'etait arretee : les
rushs deja traites portent le statut `analyzed` et sont sautes, sauf demande
explicite de reanalyse.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from . import dedupe
from .analyze import ShotWindow, analyze_rush, shot_to_row
from .config import SIDECAR_EXTENSIONS, VIDEO_EXTENSIONS, Settings
from .db import Db
from .ffmpeg import cut_segment, extract_thumbnail, make_proxy
from .probe import content_key, read_meta
from .score import judge, segment_rows, verdict_row

Progress = Callable[[str, int, int], None]


def _noop(_label: str, _done: int, _total: int) -> None:
    return None


# ---------------------------------------------------------------------------
# Etape 1 : indexation


def video_files(root: Path) -> list[Path]:
    """Les vidéos d'un dossier de projet (hors miniatures caméra et `.rushcut`)."""
    return [
        p
        for p in sorted(root.rglob("*"))
        if p.is_file()
        and p.suffix.lower() in VIDEO_EXTENSIONS
        and p.suffix.lower() not in SIDECAR_EXTENSIONS
        and ".rushcut" not in p.parts
    ]


def needs_sort(db: Db) -> bool:
    """Vrai s'il reste des vidéos jamais indexées ou pas encore analysées.

    Sert à l'ouverture d'un dossier : on lance le tri tout seul au lieu
    d'afficher une bibliothèque vide.
    """
    root = db.project.root
    known = {r["rel_path"] for r in db.rushes()}
    if any(str(p.relative_to(root)) not in known for p in video_files(root)):
        return True
    return any(r["status"] == "pending" for r in db.rushes())


def scan(db: Db, *, progress: Progress = _noop) -> int:
    """Indexe les fichiers video du dossier et lit leurs metadonnees.

    Rapide : aucune image n'est decodee ici. L'interface peut donc afficher la
    bibliotheque complete en quelques secondes, avant toute analyse.
    """
    settings = db.settings()
    root = db.project.root
    files = video_files(root)

    run = db.start_run("scan", len(files), settings)
    done = errors = 0
    for i, path in enumerate(files, 1):
        progress(path.name, i, len(files))
        try:
            meta = read_meta(path, slowmo_fps_threshold=settings.slowmo_fps_threshold)
            key = content_key(path)
            existing = db.conn.execute(
                "SELECT id, status FROM rushes WHERE content_key=?", (key,)
            ).fetchone()
            cols = dict(
                rel_path=str(path.relative_to(root)),
                filename=path.name,
                content_key=key,
                size_bytes=path.stat().st_size,
                mtime=path.stat().st_mtime,
                duration_s=meta.duration_s,
                width=meta.width,
                height=meta.height,
                fps=meta.fps,
                codec=meta.codec,
                pix_fmt=meta.pix_fmt,
                bit_depth=meta.bit_depth,
                color_profile=meta.color_profile,
                rotation=meta.rotation,
                has_audio=int(meta.has_audio),
                camera=meta.camera,
                camera_model=meta.camera_model,
                shot_at=meta.shot_at,
                is_slowmo=int(meta.is_slowmo),
                probe_json=json.dumps(meta.raw, ensure_ascii=False),
                # Un rush deja analyse garde son statut : seuls les nouveaux
                # fichiers repassent en attente.
                status=(existing["status"] if existing else "pending"),
            )
            if existing and existing["status"] == "analyzed":
                # Le profil d'un rush analyse vient de l'image (D-Log
                # detecte), pas des metadonnees : une reindexation ne doit pas
                # le ramener a « rec709 ».
                cols.pop("color_profile")
            db.upsert_rush(**cols)
            done += 1
        except Exception as exc:  # noqa: BLE001 - un fichier illisible ne doit pas tout arreter
            errors += 1
            db.upsert_rush(
                rel_path=str(path.relative_to(root)),
                filename=path.name,
                content_key=content_key(path) if path.is_file() else path.name,
                size_bytes=path.stat().st_size if path.is_file() else 0,
                mtime=path.stat().st_mtime if path.is_file() else 0.0,
                status="error",
                error=str(exc),
            )

    assign_day_labels(db)
    db.finish_run(run, done, errors)
    return done


def assign_day_labels(db: Db) -> None:
    """Numerote les journees de tournage : J1, J2, ... dans l'ordre des dates.

    Sert aux filtres de la bibliotheque et permet au montage automatique de
    rester chronologique sans que l'utilisateur ait rien a saisir.
    """
    rows = db.conn.execute(
        "SELECT id, shot_at FROM rushes WHERE shot_at IS NOT NULL ORDER BY shot_at"
    ).fetchall()
    days: dict[str, str] = {}
    for row in rows:
        day = str(row["shot_at"])[:10]
        if day not in days:
            days[day] = f"J{len(days) + 1}"
    for row in rows:
        db.conn.execute(
            "UPDATE rushes SET day_label=? WHERE id=?",
            (days[str(row["shot_at"])[:10]], row["id"]),
        )
    db.conn.commit()


# ---------------------------------------------------------------------------
# Etape 2 : analyse d'image


def analyze(
    db: Db,
    *,
    force: bool = False,
    limit: int | None = None,
    progress: Progress = _noop,
) -> tuple[int, int]:
    """Analyse les rushs en attente. Retourne (traites, erreurs)."""
    settings = db.settings()
    pending = db.rushes(None if force else "pending")
    if not force:
        pending = [r for r in pending if r["status"] == "pending"]
    if limit:
        pending = pending[:limit]

    run = db.start_run("analyze", len(pending), settings)
    done = errors = 0
    for i, row in enumerate(pending, 1):
        progress(row["filename"], i, len(pending))
        path = db.project.root / row["rel_path"]
        try:
            meta = read_meta(path, slowmo_fps_threshold=settings.slowmo_fps_threshold)
            result = analyze_rush(path, meta, settings)
            _store_analysis(db, row["id"], result.shots, settings, row)
            thumb_rel = f"{row['id']}.jpg"
            ok = extract_thumbnail(
                path, db.project.thumb_dir / thumb_rel, at_s=result.thumb_at_s
            )
            db.update_rush(
                row["id"],
                status="analyzed",
                error=None,
                analyzed_at=datetime.now().isoformat(timespec="seconds"),
                color_profile=result.color_profile,
                color_confidence=result.color_confidence,
                color_reasons=json.dumps(result.color_reasons, ensure_ascii=False),
                camera_model=meta.camera_model,
                thumb_rel=thumb_rel if ok else None,
            )
            done += 1
        except Exception as exc:  # noqa: BLE001
            errors += 1
            db.set_rush_status(
                row["id"], "error", f"{exc}\n{traceback.format_exc(limit=3)}"
            )

    db.finish_run(run, done, errors)
    return done, errors


def _store_analysis(
    db: Db, rush_id: int, shots: list[ShotWindow], settings: Settings, rush_row
) -> None:
    """Ecrit plans, verdicts et segments d'un rush."""
    camera = rush_row["camera"] or "AUTRE"
    is_slowmo = bool(rush_row["is_slowmo"])

    rows = []
    verdicts = []
    for shot in shots:
        v = judge(shot, settings, camera=camera, is_slowmo=is_slowmo)
        verdicts.append(v)
        rows.append({**shot_to_row(shot), **verdict_row(v)})

    shot_ids = db.replace_shots(rush_id, rows)

    segments = [
        row
        for shot_id, shot, v in zip(shot_ids, shots, verdicts)
        if v.verdict == "keep"
        for row in segment_rows(shot_id, shot, v.score, settings)
    ]
    db.replace_segments(rush_id, segments)


# ---------------------------------------------------------------------------
# Etape 3 : doublons


def mark_duplicates(db: Db, *, progress: Progress = _noop) -> int:
    """Marque les plans doublons. Toujours recalculable de zero."""
    settings = db.settings()
    if not settings.dedupe_enabled:
        return 0

    # On repart d'un etat propre : un plan precedemment marque doublon
    # redevient garde avant d'etre reevalue.
    db.conn.execute(
        "UPDATE shots SET verdict='keep', dup_of=NULL, reason='exploitable' "
        "WHERE verdict='dup'"
    )
    db.conn.commit()

    shots = db.shots()
    groups = dedupe.find_groups(
        shots,
        hamming_max=settings.dedupe_hamming_max,
        time_window_min=settings.dedupe_time_window_min,
    )

    run = db.start_run("dedupe", len(groups), settings)
    marked = 0
    for i, group in enumerate(groups, 1):
        progress(group.winner_label, i, len(groups))
        for shot_id, distance in group.duplicates:
            db.update_shot(
                shot_id,
                verdict="dup",
                dup_of=group.winner_id,
                reason=f"doublon de {group.winner_label}",
                why=(
                    f"Cadrage quasi identique à {group.winner_label} "
                    f"(distance {distance}/64), même source et même moment de "
                    f"la journée. Le plan gardé a un meilleur score."
                ),
            )
            db.conn.execute(
                "UPDATE segments SET kept=0 WHERE shot_id=? AND origin='auto'",
                (shot_id,),
            )
            marked += 1
    db.conn.commit()
    db.finish_run(run, len(groups), 0, f"{marked} plans marques doublons")
    return marked


# ---------------------------------------------------------------------------
# Etape 4 : proxys


def build_proxies(
    db: Db, *, force: bool = False, progress: Progress = _noop
) -> tuple[int, int]:
    """Genere les proxys de lecture. Etape la plus lente, et la plus optionnelle.

    Les proxys ne servent qu'a la fluidite de la revue : l'export final repart
    toujours du fichier source, en pleine qualite.
    """
    settings = db.settings()
    if not settings.proxy_enabled:
        return 0, 0

    rushes = [r for r in db.rushes() if r["status"] in ("analyzed", "pending")]
    todo = [
        r
        for r in rushes
        if force or not (r["proxy_rel"] and (db.project.proxy_dir / r["proxy_rel"]).is_file())
    ]

    run = db.start_run("proxy", len(todo), settings)
    done = errors = 0
    for i, row in enumerate(todo, 1):
        progress(row["filename"], i, len(todo))
        src = db.project.root / row["rel_path"]
        rel = f"{row['id']}.mp4"
        ok = make_proxy(
            src,
            db.project.proxy_dir / rel,
            height=settings.proxy_height,
            encoder=settings.proxy_encoder,
            crf=settings.proxy_crf,
        )
        if ok:
            db.update_rush(row["id"], proxy_rel=rel)
            done += 1
        else:
            errors += 1
    db.finish_run(run, done, errors)
    return done, errors


# ---------------------------------------------------------------------------
# Tout enchaine


def run_all(
    db: Db,
    *,
    force: bool = False,
    with_proxies: bool = True,
    limit: int | None = None,
    progress: Progress = _noop,
) -> dict[str, int]:
    """Les quatre etapes du tri, dans l'ordre."""
    indexed = scan(db, progress=progress)
    analyzed, errors = analyze(db, force=force, limit=limit, progress=progress)
    dups = mark_duplicates(db, progress=progress)
    proxies = 0
    if with_proxies:
        proxies, _ = build_proxies(db, force=force, progress=progress)
    return {
        "indexes": indexed,
        "analyses": analyzed,
        "erreurs": errors,
        "doublons": dups,
        "proxys": proxies,
    }


def build_shot_thumbnails(
    db: Db, *, force: bool = False, progress: Progress = _noop
) -> tuple[int, int]:
    """Genere une vignette par plan, au milieu du segment retenu.

    L'ecran de revue en affiche une par decision. Les generer a la demande
    marche pour une poignee de plans, mais pas pour plusieurs centaines :
    ouvrir un fichier 4K HEVC coute environ une seconde, et la grille les
    reclame toutes en meme temps. On les fabrique donc en lot, une fois.

    Quatre en parallele : au-dela, le disque devient le goulot et on ne gagne
    plus rien.
    """
    from concurrent.futures import ThreadPoolExecutor

    rows = db.conn.execute(
        """
        SELECT s.id, s.start_s, s.end_s, r.rel_path, r.proxy_rel,
               (SELECT MIN(start_s) FROM segments g
                 WHERE g.shot_id = s.id AND g.kept = 1) AS seg_start
        FROM shots s JOIN rushes r ON r.id = s.rush_id
        ORDER BY s.id
        """
    ).fetchall()

    thumb_dir = db.project.thumb_dir
    todo = [
        r for r in rows
        if force or not (thumb_dir / f"shot-{r['id']}.jpg").is_file()
    ]

    run = db.start_run("thumbs", len(todo), db.settings())
    done = errors = 0

    def one(row) -> bool:
        proxy = db.project.proxy_dir / row["proxy_rel"] if row["proxy_rel"] else None
        src = (
            proxy
            if proxy and proxy.is_file()
            else db.project.root / row["rel_path"]
        )
        at = (
            row["seg_start"] + 1.0
            if row["seg_start"] is not None
            else row["start_s"] + (row["end_s"] - row["start_s"]) / 2
        )
        return extract_thumbnail(
            src, thumb_dir / f"shot-{row['id']}.jpg", at_s=at, height=360
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        for i, ok in enumerate(pool.map(one, todo), 1):
            progress(f"vignette {i}", i, len(todo))
            done += ok
            errors += not ok

    db.finish_run(run, done, errors)
    return done, errors


def export_clips(
    db: Db,
    out_dir: Path | None = None,
    *,
    precise: bool = False,
    height: int | None = None,
    limit: int | None = None,
    progress: Progress = _noop,
) -> tuple[Path, int, int]:
    """Decoupe chaque segment retenu dans son propre fichier.

    C'est la seule facon de juger un tri : on regarde ce que le moteur a choisi.
    Les fichiers sont nommes par score decroissant, pour que les meilleurs plans
    arrivent en tete dans l'explorateur.
    """
    out_dir = out_dir or (db.project.rushcut_dir / "apercu")
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = db.conn.execute(
        """
        SELECT sg.start_s, sg.end_s, sg.score, r.rel_path, r.filename, s.idx
        FROM segments sg
        JOIN shots s  ON s.id = sg.shot_id
        JOIN rushes r ON r.id = sg.rush_id
        WHERE sg.kept = 1 AND COALESCE(s.user_verdict, s.verdict) = 'keep'
        ORDER BY sg.score DESC, r.filename, s.idx, sg.start_s
        """
    ).fetchall()
    if limit:
        rows = rows[:limit]

    done = errors = 0
    for rank, r in enumerate(rows, 1):
        progress(r["filename"], rank, len(rows))
        stem = Path(r["filename"]).stem
        name = (
            f"{rank:03d}_score{r['score']:.0f}_{stem}"
            f"_pl{r['idx']}_{r['start_s']:.0f}s.mp4"
        )
        ok = cut_segment(
            db.project.root / r["rel_path"],
            out_dir / name,
            start_s=r["start_s"],
            end_s=r["end_s"],
            precise=precise,
            height=height,
        )
        done += ok
        errors += not ok
    return out_dir, done, errors


def export_segments(db: Db, out: Path) -> Path:
    """Exporte les segments retenus en JSON : l'entree du montage automatique.

    C'est ce fichier que la phase suivante enverra au realisateur IA, puis a
    FFmpeg. Il ne contient que du texte, jamais de video.
    """
    rows = db.conn.execute(
        """
        SELECT sg.id, sg.start_s, sg.end_s, sg.score,
               r.rel_path, r.filename, r.camera, r.fps, r.is_slowmo,
               r.day_label, r.shot_at, r.color_profile, r.width, r.height,
               s.idx, s.reason, s.sharpness, s.stability, s.exposure,
               s.composition, s.motion
        FROM segments sg
        JOIN shots s  ON s.id = sg.shot_id
        JOIN rushes r ON r.id = sg.rush_id
        WHERE sg.kept = 1
          AND COALESCE(s.user_verdict, s.verdict) = 'keep'
        ORDER BY r.shot_at, r.filename, s.idx
        """
    ).fetchall()

    payload = {
        "projet": str(db.project.root),
        "genere_le": datetime.now().isoformat(timespec="seconds"),
        "reglages": json.loads(db.settings().to_json()),
        "segments": [
            {
                "id": r["id"],
                "fichier": r["rel_path"],
                "plan": r["idx"],
                "debut_s": round(r["start_s"], 3),
                "fin_s": round(r["end_s"], 3),
                "duree_s": round(r["end_s"] - r["start_s"], 3),
                "score": r["score"],
                "source": r["camera"],
                "fps": r["fps"],
                "ralenti_possible": bool(r["is_slowmo"]),
                "jour": r["day_label"],
                "tourne_le": r["shot_at"],
                "profil": r["color_profile"],
                "resolution": f"{r['width']}x{r['height']}",
                "raison": r["reason"],
                "mesures": {
                    "nettete": r["sharpness"],
                    "stabilite": r["stability"],
                    "exposition": r["exposure"],
                    "composition": r["composition"],
                    "mouvement": r["motion"],
                },
            }
            for r in rows
        ],
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return out
