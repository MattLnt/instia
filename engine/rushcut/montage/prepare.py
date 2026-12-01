"""Préparation d'un montage avant rendu : cadrage et étalonnage plan par plan.

Le réalisateur décide *quoi* montrer ; ce module décide *comment* le cadrer
et le colorer, plan par plan :

  * **cadrage** — où placer la fenêtre 9:16 dans une image 16:9 pour garder
    le sujet (voir `rushcut.reframe`) ;
  * **couleur** — une LUT 3D par plan qui enchaîne, en une seule opération :
    normalisation de la caméra (D-Log, D-Log M, HLG… vers Rec.709),
    équilibrage (exposition et balance des blancs harmonisées entre plans et
    entre caméras), puis le look du style (voir `rushcut.color`).

Tout est mis en cache dans `<projet>/.rushcut/cache/` : refaire un rendu, ou
le même montage dans un autre style, ne recalcule que ce qui a changé.

Chaque étape est facultative et tolérante : si un module manque ou échoue,
le plan est rendu avec un cadrage centré ou sans LUT, et la raison est
consignée — un rendu sort toujours.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .models import Clip, Edl
from .render import band_size

Progress = Callable[[str, int, int], None]

# LUTs constructeur (téléchargées par `rushcut luts`) : engine/luts/dji/
OFFICIAL_LUTS = Path(__file__).resolve().parents[2] / "luts" / "dji"


def _noop(_l: str, _d: int, _t: int) -> None:
    return None


@dataclass
class Prepared:
    """Ce que le rendu doit savoir en plus de la liste de montage."""

    luts: list[Path | None]
    notes: list[str] = field(default_factory=list)   # une ligne par plan
    warnings: list[str] = field(default_factory=list)


def _key(*parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def _cached_json(path: Path, compute: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    data = compute()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


# ---------------------------------------------------------------------------
# Cadrage


def frame_clips(
    edl: Edl, root: Path, cache: Path, *, progress: Progress = _noop
) -> list[str]:
    """Calcule le cadrage des plans qui n'en ont pas. Retourne les avertissements."""
    warnings: list[str] = []
    try:
        from ..reframe import analyze_framing
    except Exception as exc:  # noqa: BLE001
        return [f"cadrage intelligent indisponible ({exc}) : cadrage centré"]

    bw, bh = band_size(edl)
    aspect = bw / bh
    todo = [c for c in edl.clips if c.framing is None and c.src_w and c.src_h]
    for i, clip in enumerate(todo, 1):
        progress("cadrage des plans", i, len(todo))
        # Rien à décider si la source a déjà le ratio de sortie.
        if abs(clip.src_w / clip.src_h - aspect) < 0.02:
            continue
        path = cache / "cadrage" / (
            _key(clip.source, clip.start_s, clip.end_s, round(aspect, 4)) + ".json"
        )
        try:
            data = _cached_json(
                path,
                lambda c=clip: analyze_framing(
                    root / c.source, c.start_s, c.end_s,
                    src_w=c.src_w, src_h=c.src_h, out_aspect=aspect,
                ).to_dict(),
            )
            clip.framing = data
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"{clip.source} : cadrage centré ({exc})")
    return warnings


# ---------------------------------------------------------------------------
# Couleur


def _legacy_lut(project_luts: Path) -> Path | None:
    """Ancien chemin : une seule LUT log -> Rec.709 pour tous les rushs log."""
    try:
        from . import lut as lut_mod

        path, _ = lut_mod.resolve(project_luts)
        return path
    except Exception:  # noqa: BLE001
        return None


def color_clips(
    edl: Edl,
    root: Path,
    cache: Path,
    *,
    luts_dir: Path | None = None,
    project_luts: Path | None = None,
    balance: bool = True,
    progress: Progress = _noop,
) -> tuple[list[Path | None], list[str], list[str]]:
    """Une LUT par plan. Retourne (luts, notes par plan, avertissements)."""
    luts_dir = luts_dir or OFFICIAL_LUTS
    notes: list[str] = []
    warnings: list[str] = []
    try:
        from .. import color
    except Exception as exc:  # noqa: BLE001
        legacy = _legacy_lut(project_luts or cache)
        warnings.append(f"module couleur indisponible ({exc}) : LUT log générique")
        luts = [legacy if c.profile in ("log", "dlog", "dlog_m") else None for c in edl.clips]
        return luts, ["LUT générique" if l else "sans étalonnage" for l in luts], warnings

    look = None
    if edl.look:
        try:
            look = color.Look.from_dict(edl.look)
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"look du style illisible ({exc}) : couleurs neutres")

    luts: list[Path | None] = []
    for i, clip in enumerate(edl.clips, 1):
        progress("étalonnage des plans", i, len(edl.clips))
        bal = None
        if balance:
            path = cache / "equilibrage" / (
                _key(clip.source, clip.start_s, clip.end_s, clip.profile,
                     clip.camera_model) + ".json"
            )
            try:
                data = _cached_json(
                    path,
                    lambda c=clip: _balance_dict(
                        color.measure_balance(
                            root / c.source, c.start_s, c.end_s,
                            profile=c.profile, camera_model=c.camera_model,
                            luts_dir=luts_dir,
                        )
                    ),
                )
                bal = color.Balance(**data)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{clip.source} : équilibrage ignoré ({exc})")
        try:
            lut = color.bake_clip_lut(
                cache / "luts", profile=clip.profile, camera_model=clip.camera_model,
                luts_dir=luts_dir, look=look, balance=bal,
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"{clip.source} : LUT impossible ({exc}) — plan non étalonné")
            lut = None
        luts.append(lut)
        bits = [clip.profile]
        if bal is not None:
            bits.append(_describe_balance(bal))
        notes.append(" · ".join(bits))
    return luts, notes, warnings


def _balance_dict(b: Any) -> dict[str, Any]:
    if hasattr(b, "to_dict"):
        return b.to_dict()
    from dataclasses import asdict

    d = asdict(b)
    if "gains" in d:
        d["gains"] = list(d["gains"])
    return d


def _describe_balance(b: Any) -> str:
    try:
        ev = float(getattr(b, "exposure", 0.0))
        return f"expo {ev:+.2f} IL"
    except Exception:  # noqa: BLE001
        return "équilibré"


def prepare(
    edl: Edl,
    root: Path,
    cache: Path,
    *,
    luts_dir: Path | None = None,
    project_luts: Path | None = None,
    reframe: bool = True,
    balance: bool = True,
    progress: Progress = _noop,
) -> Prepared:
    """Cadrage puis couleur de tous les plans du montage."""
    warnings: list[str] = []
    if reframe:
        warnings += frame_clips(edl, root, cache, progress=progress)
    luts, notes, w = color_clips(
        edl, root, cache, luts_dir=luts_dir, project_luts=project_luts,
        balance=balance, progress=progress,
    )
    warnings += w
    return Prepared(luts=luts, notes=notes, warnings=warnings)


def describe_clip(clip: Clip) -> str:
    """Résumé lisible du cadrage d'un plan, pour le plan de montage."""
    f = clip.framing or {}
    if not f:
        return "centré"
    return str(f.get("reason") or "cadrage auto")
