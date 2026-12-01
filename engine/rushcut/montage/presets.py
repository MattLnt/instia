"""Les styles de montage, décrits en YAML dans `presets/`.

Un style réunit trois choses que l'on règle ensemble quand on monte :
  * le **rythme** — combien de temps de musique par plan, les transitions,
    la part de ralentis, le zoom lent ou le zoom sec ;
  * la **couleur** — le look créatif, appliqué après la normalisation de
    chaque caméra (voir `rushcut.color`) ;
  * les **finitions** — letterbox, grain, vignette, halo, fondu de fin.

Les fichiers sont lus à chaque appel de `load_presets()` : modifier un YAML
suffit, sans redémarrer quoi que ce soit. Un preset illisible est signalé et
ignoré plutôt que de bloquer tous les autres.

Emplacements lus, dans cet ordre (un nom déjà vu est remplacé par le suivant,
ce qui permet de surcharger un style fourni) :
  1. `presets/` à la racine du dépôt, puis `presets/importes/` (presets
     Lightroom convertis par `rushcut presets importer`) ;
  2. le dossier pointé par la variable d'environnement `RUSHCUT_PRESETS` ;
  3. `<projet>/.rushcut/presets/` quand un projet est fourni.
"""

from __future__ import annotations

import copy
import os
import sys
from pathlib import Path
from typing import Any

try:  # PyYAML est une dépendance déclarée, mais on reste utilisable sans.
    import yaml
except ImportError:  # pragma: no cover - dépend de l'installation
    yaml = None

# Racine du dépôt : engine/rushcut/montage/presets.py -> capclaude/
REPO_PRESETS = Path(__file__).resolve().parents[3] / "presets"

# Les quatre styles cinéma demandés, dans l'ordre de `--style all`.
CINE_STYLES = ("moody", "golden", "kodak", "blockbuster")

# Valeurs neutres : un preset ne précise que ce qui le distingue.
DEFAULT_RHYTHM: dict[str, Any] = {
    "beats_par_plan": [2, 2],
    "plan_min_s": 1.4,
    "plan_max_s": 3.0,
    "transition": "cut",
    "transition_s": 0.0,
    "part_ralentis": 0.2,
    "ken_burns": 0.0,
    "zoom_punch": 0.0,
}
DEFAULT_FINISH: dict[str, Any] = {
    "letterbox": 0.0,
    "grain": 0.0,
    "vignette": 0.0,
    "halo": 0.0,
    "fondu_noir_s": 1.0,
}

# Repli si le dossier presets/ est introuvable (paquet installé ailleurs) :
# l'application doit toujours proposer au moins ses styles historiques.
_BUILTIN: dict[str, dict[str, Any]] = {
    "dynamique": {
        "label": "Dynamique",
        "description": "coupes rapides sur chaque temps",
        "rythme": {"beats_par_plan": [1, 2], "plan_min_s": 0.8, "plan_max_s": 2.2,
                   "part_ralentis": 0.1},
    },
    "cinematique": {
        "label": "Cinématique",
        "description": "plans longs, ralentis, mouvements amples",
        "rythme": {"beats_par_plan": [4, 4], "plan_min_s": 2.5, "plan_max_s": 5.0,
                   "transition": "fade", "transition_s": 0.5, "part_ralentis": 0.45},
    },
    "recap": {
        "label": "Récap du voyage",
        "description": "chronologique, un titre par journée",
        "chronologique": True,
        "rythme": {"beats_par_plan": [2, 2], "plan_min_s": 1.4, "plan_max_s": 3.0},
    },
}


def preset_dirs(project_dir: Path | None = None) -> list[Path]:
    """Les dossiers de presets, du plus général au plus particulier."""
    dirs = [REPO_PRESETS, REPO_PRESETS / "importes"]
    env = os.environ.get("RUSHCUT_PRESETS")
    if env:
        dirs.append(Path(env))
    if project_dir is not None:
        dirs.append(Path(project_dir) / "presets")
    return [d for d in dirs if d.is_dir()]


def _normalize(name: str, raw: dict[str, Any], source: str) -> dict[str, Any]:
    """Complète un preset avec les valeurs neutres et vérifie les types."""
    rhythm = {**DEFAULT_RHYTHM, **(raw.get("rythme") or {})}
    beats = rhythm.get("beats_par_plan", [2, 2])
    if isinstance(beats, (int, float)):
        beats = [int(beats), int(beats)]
    lo, hi = int(beats[0]), int(beats[-1])
    rhythm["beats_par_plan"] = [max(1, min(lo, hi)), max(1, max(lo, hi))]
    if rhythm["transition"] not in ("cut", "fade", "fadeblack"):
        rhythm["transition"] = "cut"

    finish = {**DEFAULT_FINISH, **(raw.get("finitions") or {})}
    for k in ("letterbox", "grain", "vignette", "halo", "fondu_noir_s"):
        finish[k] = float(finish.get(k) or 0.0)

    return {
        "name": name,
        "label": str(raw.get("label") or name.capitalize()),
        "description": str(raw.get("description") or ""),
        "chronologique": bool(raw.get("chronologique", False)),
        "rythme": rhythm,
        "couleur": dict(raw.get("couleur") or {}),
        "finitions": finish,
        "source": source,
    }


def load_presets(project_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Tous les presets disponibles, normalisés, indexés par nom de fichier."""
    out = {k: _normalize(k, v, "intégré") for k, v in _BUILTIN.items()}
    if yaml is None:
        return out

    for folder in preset_dirs(project_dir):
        for path in sorted(folder.glob("*.y*ml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                if not isinstance(raw, dict):
                    raise ValueError("le fichier ne décrit pas un dictionnaire")
            except Exception as exc:  # un preset cassé ne doit rien bloquer
                print(f"[presets] {path.name} ignoré : {exc}", file=sys.stderr)
                continue
            name = path.stem.lower().replace(" ", "-")
            out[name] = _normalize(name, raw, str(path))
    return out


def get_preset(name: str, project_dir: Path | None = None) -> dict[str, Any]:
    """Un preset par son nom. Lève ValueError avec la liste des noms valides."""
    presets = load_presets(project_dir)
    key = name.lower().strip()
    if key not in presets:
        raise ValueError(
            f"style inconnu : « {name} ». Styles disponibles : "
            + ", ".join(sorted(presets))
        )
    return copy.deepcopy(presets[key])


def legacy_style(preset: dict[str, Any]) -> dict[str, Any]:
    """Vue « historique » d'un preset, celle qu'attendent le réalisateur et
    l'API de l'interface (label, desc, clip_min_s, clip_max_s...)."""
    r = preset["rythme"]
    return {
        "label": preset["label"],
        "desc": preset["description"],
        "clip_min_s": float(r["plan_min_s"]),
        "clip_max_s": float(r["plan_max_s"]),
        "transition": r["transition"],
        "transition_s": float(r["transition_s"]),
        "slowmo_share": float(r["part_ralentis"]),
        "beats": tuple(r["beats_par_plan"]),
        "ken_burns": float(r["ken_burns"]),
        "zoom_punch": float(r["zoom_punch"]),
        "chronological": preset["chronologique"],
        "preset": preset,
    }


def styles(project_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Tous les styles sous leur forme historique."""
    return {k: legacy_style(v) for k, v in load_presets(project_dir).items()}
