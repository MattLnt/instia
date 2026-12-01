"""Score composite, verdict et explication de chaque plan.

L'ecran de revue de la maquette ne montre pas seulement un verdict : il montre
la raison courte en liste et l'explication longue dans le panneau de detail.
Ces deux textes sont produits ici, a partir des memes mesures que le score,
pour qu'une decision ne soit jamais opaque.

Regle de conception : le moteur ne supprime rien. Il classe, explique, et
laisse tout recuperable en revue.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from .analyze import ShotWindow
from .config import Settings

# Ordre de priorite des motifs de rejet : on explique le defaut le plus grave,
# pas tous les defauts.
_REJECT_PRIORITY = (
    "objectif_masque",
    "image_blanche",
    "flou",
    "tremble",
    "surexpose",
    "sousexpose",
    "trop_court",
)

_REASON_SHORT = {
    "objectif_masque": "objectif masqué / poche",
    "image_blanche": "image blanche, rien à lire",
    "flou": "flou sur l'essentiel du plan",
    "tremble": "trop tremblé",
    "surexpose": "hautes lumières brûlées",
    "sousexpose": "ombres bouchées",
    "trop_court": "trop court après nettoyage",
}


@dataclass
class Verdict:
    """Decision du moteur sur un plan, avec ses deux niveaux d'explication."""

    verdict: str      # keep | reject
    reason: str       # resume court, affiche en liste
    why: str          # explication longue, panneau de detail
    score: float


def composite_score(shot: ShotWindow, settings: Settings, *, camera: str) -> float:
    """Score sur 100, moyenne ponderee des cinq axes.

    Le mouvement est traite comme un bonus a cloche et non comme un "plus c'est
    haut, mieux c'est" : un plan parfaitement fige est plat, un plan qui bouge
    trop est illisible. L'optimum est autour de 35/100 de mouvement.
    """
    w = settings.weights
    motion_bonus = 100.0 - min(abs(shot.motion - 35.0) * 2.0, 100.0)

    raw = (
        shot.sharpness * w.sharpness
        + shot.stability * w.stability
        + shot.exposure * w.exposure
        + shot.composition * w.composition
        + motion_bonus * w.motion
    ) / max(w.total(), 1e-6)

    # Un drone est mecaniquement plus stable qu'une camera a la main : juger
    # les deux a la meme aune revient a toujours preferer le drone. On recentre
    # legerement pour que les deux sources restent comparables.
    if camera == "OSMO":
        raw += 3.0
    elif camera == "DRONE":
        raw -= 1.0

    return round(max(0.0, min(100.0, raw)), 1)


def _long_explanation(
    shot: ShotWindow, settings: Settings, score: float, kept: bool, flags: list[str]
) -> str:
    """Phrase d'explication, dans le ton du panneau de detail de la maquette."""
    bits: list[str] = []

    if shot.sharpness >= 70:
        bits.append("image nette")
    elif shot.sharpness >= settings.sev.sharpness_min:
        bits.append("netteté correcte")
    else:
        bits.append("mise au point perdue sur l'essentiel du plan")

    if shot.stability >= 80:
        bits.append("mouvement fluide, aucune secousse")
    elif shot.stability >= 55:
        bits.append("quelques micro-secousses sans gravité")
    else:
        bits.append("secousses fortes sur toute la durée")

    if "surexpose" in flags:
        bits.append("hautes lumières brûlées, ciel irrécupérable")
    elif "sousexpose" in flags:
        bits.append("ombres bouchées, rien à récupérer dedans")
    elif shot.exposure >= 75:
        bits.append("exposition propre")

    if shot.motion < 8:
        bits.append("cadre quasiment fixe")
    elif shot.motion > 70:
        bits.append("mouvement très rapide, lecture difficile")

    phrase = ", ".join(bits).capitalize() + "."

    if kept:
        n = len(shot.windows)
        if n > 1:
            tail = (
                f" {n} passages retenus dans ce plan, "
                f"{shot.kept_duration_s:.1f} s au total "
                f"({', '.join(f'{s:.0f}→{e:.0f} s' for s, e in shot.windows)}). "
                f"Score {score:.0f}/100."
            )
        else:
            tail = (
                f" Fenêtre retenue : {shot.best_duration_s:.1f} s "
                f"à partir de {shot.best_start_s:.1f} s. Score {score:.0f}/100."
            )
    else:
        tail = f" Score {score:.0f}/100, sous le seuil « {settings.sev.label} »."
    return phrase + tail


def _motion_label(motion: float) -> str:
    """Caractere du mouvement — c'est l'axe qui distingue le plus deux plans
    par ailleurs tous nets et bien exposes."""
    if motion < 12:
        return "plan posé"
    if motion < 30:
        return "léger mouvement"
    if motion < 55:
        return "mouvement ample"
    return "mouvement rapide"


def judge(
    shot: ShotWindow, settings: Settings, *, camera: str = "AUTRE", is_slowmo: bool = False
) -> Verdict:
    """Verdict complet d'un plan."""
    flags = sorted(set(shot.flags))
    score = composite_score(shot, settings, camera=camera)

    fatal = [f for f in _REJECT_PRIORITY if f in flags]
    too_short = shot.best_duration_s < settings.segment_min_duration_s

    if not settings.cleanup_enabled:
        fatal = []

    if fatal or too_short:
        key = fatal[0] if fatal else "trop_court"
        reason = _REASON_SHORT[key]
        if key == "trop_court":
            why = (
                f"Une fois le début et la fin de prise retirés, il reste "
                f"{shot.best_duration_s:.1f} s, en dessous de la durée minimale "
                f"de {settings.segment_min_duration_s:.0f} s."
            )
        else:
            why = _long_explanation(shot, settings, score, False, flags)
        return Verdict("reject", reason, why, score)

    # La raison courte doit distinguer un plan d'un autre, sinon la liste de
    # revue affiche cinquante fois la meme phrase et ne sert a rien.
    reason_bits = [_motion_label(shot.motion)]
    if is_slowmo:
        reason_bits.insert(0, "50p")
    if shot.sharpness >= 75:
        reason_bits.append("très net")
    elif shot.sharpness < settings.sev.sharpness_min + 12:
        reason_bits.append("netteté juste")
    if shot.stability < 70:
        reason_bits.append("un peu tremblé")
    if shot.exposure >= 95:
        reason_bits.append("belle lumière")
    elif shot.exposure < 60:
        reason_bits.append("exposition limite")
    if len(shot.windows) > 1:
        reason_bits.append(f"{len(shot.windows)} passages")

    return Verdict(
        "keep",
        ", ".join(reason_bits),
        _long_explanation(shot, settings, score, True, flags),
        score,
    )


def segment_rows(
    shot_id: int, shot: ShotWindow, score: float, settings: Settings
) -> list[dict]:
    """Les segments effectivement retenus sur un plan garde.

    Une longue prise continue en fournit plusieurs ; les fenetres plus courtes
    que la duree minimale sont ecartees ici, pour ne pas polluer le montage
    avec des bouts de 1 s.
    """
    return [
        {
            "shot_id": shot_id,
            "start_s": round(start, 3),
            "end_s": round(end, 3),
            "score": score,
            "origin": "auto",
            "kept": 1,
        }
        for start, end in shot.windows
        if end - start >= settings.segment_min_duration_s
    ]


def verdict_row(v: Verdict) -> dict:
    return {"verdict": v.verdict, "reason": v.reason, "why": v.why, "score": v.score}


def flags_of(row_flags: str | None) -> list[str]:
    if not row_flags:
        return []
    try:
        return list(json.loads(row_flags))
    except (ValueError, TypeError):
        return []
