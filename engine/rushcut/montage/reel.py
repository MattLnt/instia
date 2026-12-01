"""`rushcut reel` : du dossier de rushs au reel Instagram, en une commande.

Enchaîne, en ne recalculant que ce qui manque :

  1. tri incrémental du dossier (index, analyse, doublons — sans proxys) ;
  2. analyse de la musique (tempo, temps forts, montée) ;
  3. montage dans le ou les styles demandés ;
  4. cadrage intelligent et étalonnage plan par plan ;
  5. planche contact + plan de montage JSON ;
  6. rendu (sauf en `--dry-run`).

Le plan JSON écrit à côté de la vidéo contient tout ce qu'il faut pour
retoucher sans rien recalculer : les plans, leur cadrage, leur couleur, et une
liste de plans de remplacement possibles. `rerender()` refait la vidéo à
partir de ce fichier (éventuellement modifié à la main ou par Claude), et
`replace_clip()` remplace un plan par le meilleur candidat compatible.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Callable

from ..db import open_project
from ..pipeline import run_all
from .contact import make_contact_sheet
from .director import Candidate
from .models import Clip, Edl
from .music import Beats, analyze as analyze_music
from .presets import CINE_STYLES
from .prepare import prepare
from .render import RenderResult, render
from .service import candidates, make_edl

Progress = Callable[[str, int, int], None]
PLAN_VERSION = 1


def _noop(_l: str, _d: int, _t: int) -> None:
    return None


@dataclass
class ReelRequest:
    folder: Path
    music: Path | None = None
    style: str = "moody"            # un nom de preset, ou "all"
    duration_s: float = 15.0
    title: str = ""                 # titre de lieu ; vide = pas de titre
    dry_run: bool = False
    quality: str = "rapide"         # rapide (veryfast) | best (slow)
    out_dir: Path = field(default_factory=lambda: Path.cwd() / "exports")
    seed: int = 0
    kenburns: bool = True
    letterbox: float | None = None  # None = celui du style ; 0 = aucun
    energy: float = 0.0             # -1 calme .. +1 énergique
    fmt: str = "9:16"
    director: str = "local"
    reframe: bool = True


@dataclass
class ReelOutput:
    style: str
    edl: Edl
    plan_json: Path
    contact_sheet: Path
    video: Path | None
    render: RenderResult | None
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return self.video is None or bool(self.render and self.render.ok)


# ---------------------------------------------------------------------------
# Nommage


def slug(text: str) -> str:
    """« Lisbonne, Portugal » -> « lisbonne-portugal » (sans accents)."""
    norm = unicodedata.normalize("NFKD", text)
    ascii_ = "".join(ch for ch in norm if ord(ch) < 128).lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_).strip("-") or "reel"


def output_stem(place: str, style: str, out_dir: Path, *, day: date | None = None) -> Path:
    """`exports/lieu_style_date` — avec un suffixe si le fichier existe déjà,
    pour ne jamais écraser un rendu précédent."""
    base = f"{slug(place)}_{style}_{(day or date.today()).isoformat()}"
    stem = out_dir / base
    n = 2
    while stem.with_suffix(".mp4").exists() or stem.with_suffix(".json").exists():
        stem = out_dir / f"{base}-{n}"
        n += 1
    return stem


def styles_for(style: str) -> list[str]:
    return list(CINE_STYLES) if style.lower() in ("all", "tous") else [style.lower()]


# ---------------------------------------------------------------------------
# Plan de montage JSON


def _alternatives(pool: list[Candidate], edl: Edl, limit: int = 24) -> list[dict[str, Any]]:
    """Les meilleurs plans non utilisés : la matière des retouches."""
    used = {c.segment_id for c in edl.clips}
    out = []
    for c in sorted(pool, key=lambda c: -c.score):
        if c.segment_id in used:
            continue
        out.append({
            "segment_id": c.segment_id, "rush_id": c.rush_id, "source": c.source,
            "start_s": round(c.start_s, 3), "end_s": round(c.end_s, 3),
            "duree_s": round(c.duration_s, 2), "score": round(c.score, 1),
            "mouvement": round(c.motion, 1), "fps": c.fps, "largeur": c.width,
            "hauteur": c.height, "profil": c.profile, "camera_model": c.camera_model,
            "raison": c.reason,
        })
        if len(out) >= limit:
            break
    return out


def write_plan(
    path: Path,
    edl: Edl,
    *,
    project: Path,
    video: Path | None,
    contact: Path,
    luts: list[Path | None],
    notes: list[str],
    warnings: list[str],
    alternatives: list[dict[str, Any]],
    beats: Beats | None,
) -> Path:
    """Écrit le plan de montage : lisible par un humain, rejouable par l'outil."""
    timeline = []
    t = 0.0
    for i, c in enumerate(edl.clips):
        start = t - (min(c.transition_s, c.timeline_duration_s * 0.5)
                     if i > 0 and c.transition != "cut" else 0.0)
        t = start + c.timeline_duration_s
        timeline.append({
            "plan": i + 1,
            "debut_s": round(start, 3),
            "fin_s": round(t, 3),
            "source": c.source,
            "pourquoi": c.why,
            "couleur": notes[i] if i < len(notes) else "",
            "cadrage": (c.framing or {}).get("reason", "centré"),
        })
    payload = {
        "version": PLAN_VERSION,
        "projet": str(project),
        "video": str(video) if video else None,
        "planche_contact": str(contact),
        "musique": {
            "fichier": edl.music_path,
            "depart_s": edl.music_offset_s,
            "bpm": beats.bpm if beats else None,
        },
        "resume": edl.note,
        "timeline": timeline,
        "montage": edl.to_dict(),
        "luts": [str(p) if p else None for p in luts],
        "alternatives": alternatives,
        "avertissements": warnings,
        "aide": (
            "Retoucher : modifiez « montage.clips » (ordre, start_s/end_s, speed, "
            "zoom0/zoom1, framing) ou « montage.look » / « montage.finish », puis "
            "`rushcut rendu <ce fichier>`. Remplacer un plan : "
            "`rushcut remplacer <ce fichier> <numéro>`."
        ),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_plan(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "montage" not in data:
        raise ValueError(f"{path} n'est pas un plan de montage RushCut")
    return data


# ---------------------------------------------------------------------------
# Commande principale


def _apply_overrides(edl: Edl, req: ReelRequest) -> None:
    if req.letterbox is not None:
        edl.finish["letterbox"] = float(req.letterbox)


def build_one(
    db,
    req: ReelRequest,
    style: str,
    beats: Beats | None,
    pool: list[Candidate],
    *,
    progress: Progress = _noop,
) -> ReelOutput:
    """Un reel dans un style : montage, préparation, planche, plan, rendu."""
    root = db.project.root
    place = req.title or root.name
    edl, _ = make_edl(
        db,
        name=place,
        style=style,
        duration_s=req.duration_s,
        fmt=req.fmt,
        music=req.music,
        titles=bool(req.title),
        seed=req.seed,
        director=req.director,
        place=req.title,
        kenburns=req.kenburns,
        energy=req.energy,
        beats=beats,
    )
    _apply_overrides(edl, req)

    prepared = prepare(
        edl, root, db.project.rushcut_dir / "cache",
        project_luts=db.project.rushcut_dir / "luts",
        reframe=req.reframe, progress=progress,
    )

    stem = output_stem(place, style, req.out_dir)
    contact = make_contact_sheet(
        edl, root, stem.with_name(stem.name + "_planche.jpg"), luts=prepared.luts,
        title=f"{place} - {style} - {edl.duration_s:.1f} s",
    )
    video = None if req.dry_run else stem.with_suffix(".mp4")
    plan = stem.with_suffix(".json")
    alternatives = _alternatives(pool, edl)
    shifted = beats.shifted(edl.music_offset_s) if beats else None

    result = None
    if video is not None:
        progress(f"rendu {style}", 0, 1)
        result = render(edl, root, video, luts=prepared.luts, quality=req.quality)
        if not result.ok:
            prepared.warnings.append(f"rendu en échec : {result.error}")
            video = None

    write_plan(
        plan, edl, project=root, video=video, contact=contact, luts=prepared.luts,
        notes=prepared.notes, warnings=prepared.warnings, alternatives=alternatives,
        beats=shifted,
    )
    return ReelOutput(style, edl, plan, contact, video, result, prepared.warnings)


def run_reel(req: ReelRequest, *, progress: Progress = _noop) -> list[ReelOutput]:
    """Le reel complet, dans un style ou dans les quatre (`style="all"`)."""
    folder = Path(req.folder).resolve()
    if not folder.is_dir():
        raise FileNotFoundError(f"dossier introuvable : {folder}")
    if req.music is not None and not Path(req.music).is_file():
        raise FileNotFoundError(f"musique introuvable : {req.music}")
    if not 7 <= req.duration_s <= 60:
        raise ValueError("la durée doit être comprise entre 7 et 60 secondes")

    outputs: list[ReelOutput] = []
    with open_project(folder) as db:
        # Tri incrémental : seuls les rushs nouveaux ou modifiés sont analysés.
        run_all(db, with_proxies=False, progress=progress)
        pool = candidates(db)
        if not pool:
            raise ValueError(
                "aucun plan exploitable dans ce dossier (tout est flou, tremblé ou "
                "trop court ?) — voir `rushcut revue`"
            )
        beats = analyze_music(Path(req.music)) if req.music else None
        for style in styles_for(req.style):
            outputs.append(build_one(db, req, style, beats, pool, progress=progress))
    return outputs


# ---------------------------------------------------------------------------
# Retouches


def rerender(
    plan_path: Path,
    *,
    quality: str = "rapide",
    out: Path | None = None,
    dry_run: bool = False,
    progress: Progress = _noop,
) -> ReelOutput:
    """Refait la vidéo depuis un plan JSON (éventuellement retouché).

    Le cadrage et l'équilibrage déjà calculés sont dans le plan ou en cache :
    seul ce qui a changé est recalculé, puis la vidéo est réencodée.
    """
    plan_path = Path(plan_path)
    data = read_plan(plan_path)
    edl = Edl.from_dict(data["montage"])
    problems = edl.validate()
    if problems:
        raise ValueError("plan invalide : " + "; ".join(problems))
    root = Path(data["projet"])
    with open_project(root) as db:
        prepared = prepare(
            edl, root, db.project.rushcut_dir / "cache",
            project_luts=db.project.rushcut_dir / "luts", progress=progress,
        )
        pool = candidates(db)
    contact = make_contact_sheet(
        edl, root, plan_path.with_name(plan_path.stem + "_planche.jpg"),
        luts=prepared.luts, title=f"{edl.name} - {edl.style} (retouche)",
    )
    video = None if dry_run else (out or plan_path.with_suffix(".mp4"))
    result = None
    if video is not None:
        result = render(edl, root, video, luts=prepared.luts, quality=quality)
        if not result.ok:
            prepared.warnings.append(f"rendu en échec : {result.error}")
            video = None
    write_plan(
        plan_path, edl, project=root, video=video, contact=contact,
        luts=prepared.luts, notes=prepared.notes, warnings=prepared.warnings,
        alternatives=_alternatives(pool, edl), beats=None,
    )
    return ReelOutput(edl.style, edl, plan_path, contact, video, result, prepared.warnings)


def replace_clip(plan_path: Path, number: int, *, segment_id: int | None = None) -> Clip:
    """Remplace le plan n° `number` (1 = premier) dans le plan JSON.

    Sans `segment_id`, prend la meilleure alternative qui tient la durée et ne
    vient pas du même rush que ses voisins. La durée sur la timeline est
    conservée : les coupes suivantes restent sur le temps.
    """
    plan_path = Path(plan_path)
    data = read_plan(plan_path)
    edl = Edl.from_dict(data["montage"])
    if not 1 <= number <= len(edl.clips):
        raise ValueError(f"le montage a {len(edl.clips)} plans : pas de plan {number}")
    i = number - 1
    old = edl.clips[i]
    neighbours = {edl.clips[j].rush_id for j in (i - 1, i + 1) if 0 <= j < len(edl.clips)}
    alts = data.get("alternatives") or []
    need = old.timeline_duration_s

    def fits(a: dict[str, Any]) -> bool:
        return a["rush_id"] not in neighbours and a["duree_s"] >= need - 1e-3

    if segment_id is not None:
        pick = next((a for a in alts if a["segment_id"] == segment_id), None)
        if pick is None:
            raise ValueError(f"segment {segment_id} absent des alternatives du plan")
    else:
        pick = next((a for a in alts if fits(a)), None)
        if pick is None:
            raise ValueError("aucune alternative assez longue et d'un autre rush")

    speed = 1.0  # l'alternative n'a pas forcément la cadence d'un ralenti
    new = Clip(
        segment_id=pick["segment_id"], rush_id=pick["rush_id"], source=pick["source"],
        start_s=pick["start_s"], end_s=round(pick["start_s"] + need * speed, 3),
        speed=speed, transition=old.transition, transition_s=old.transition_s,
        why=f"remplace le plan {number} · {pick.get('raison') or 'alternative'}",
        zoom0=old.zoom0, zoom1=old.zoom1, punch=old.punch, framing=None,
        src_fps=pick.get("fps") or 0.0, src_w=pick.get("largeur") or 0,
        src_h=pick.get("hauteur") or 0, profile=pick.get("profil") or "rec709",
        camera_model=pick.get("camera_model") or "",
    )
    edl.clips[i] = new
    # L'ancien plan redevient une alternative, le nouveau n'en est plus une.
    data["alternatives"] = [a for a in alts if a["segment_id"] != pick["segment_id"]] + [{
        "segment_id": old.segment_id, "rush_id": old.rush_id, "source": old.source,
        "start_s": old.start_s, "end_s": old.end_s, "duree_s": round(old.source_duration_s, 2),
        "score": None, "mouvement": None, "fps": old.src_fps, "largeur": old.src_w,
        "hauteur": old.src_h, "profil": old.profile, "camera_model": old.camera_model,
        "raison": "ancien plan " + str(number),
    }]
    data["montage"] = edl.to_dict()
    plan_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return new
