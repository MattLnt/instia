"""La liste de montage : ce que le realisateur produit, ce que le rendu execute.

C'est le contrat entre les deux moities de la phase 4. Le realisateur — local
ou Claude — ne fait que remplir cette structure ; le moteur de rendu ne lit
rien d'autre. Resultat : on peut changer de realisateur sans toucher au rendu,
et verifier un montage sans encoder une seule image.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

# Formats de sortie proposes par l'ecran de montage.
FORMATS: dict[str, tuple[int, int]] = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "16:9": (1920, 1080),
}

# Transitions gerees par le rendu. Volontairement peu nombreuses : chacune est
# implementee et testee, plutot qu'un catalogue dont la moitie ne marche pas.
TRANSITIONS = ("cut", "fade", "fadeblack", "wipeleft", "slideup", "zoom")

STYLES = {
    "dynamique": {
        "label": "Dynamique",
        "desc": "coupes rapides sur chaque temps",
        "clip_min_s": 0.8,
        "clip_max_s": 2.2,
        "transition": "cut",
        "slowmo_share": 0.1,
    },
    "cinematique": {
        "label": "Cinématique",
        "desc": "plans longs, ralentis, mouvements amples",
        "clip_min_s": 2.5,
        "clip_max_s": 5.0,
        "transition": "fade",
        "slowmo_share": 0.45,
    },
    "recap": {
        "label": "Récap du voyage",
        "desc": "chronologique, un titre par journée",
        "clip_min_s": 1.4,
        "clip_max_s": 3.0,
        "transition": "cut",
        "slowmo_share": 0.2,
    },
}


@dataclass
class Clip:
    """Un plan dans le montage, avec son point d'entree dans le rush source."""

    segment_id: int
    rush_id: int
    source: str          # chemin relatif du rush
    start_s: float       # point d'entree dans le rush
    end_s: float         # point de sortie dans le rush
    speed: float = 1.0   # 0.5 = ralenti deux fois, 1.0 = vitesse reelle
    transition: str = "cut"
    transition_s: float = 0.0
    why: str = ""        # pourquoi ce plan a cette place — affiche en revue

    @property
    def source_duration_s(self) -> float:
        """Duree prise dans le rush."""
        return max(0.0, self.end_s - self.start_s)

    @property
    def timeline_duration_s(self) -> float:
        """Duree occupee dans le montage, une fois le ralenti applique."""
        return self.source_duration_s / max(self.speed, 1e-6)


@dataclass
class Title:
    """Un titre incruste, dans le style des covers : serif doré + légende."""

    text: str
    subtitle: str = ""
    at_s: float = 0.0
    duration_s: float = 2.5


@dataclass
class Edl:
    """La liste de montage complete."""

    name: str
    style: str
    target_duration_s: float
    width: int
    height: int
    fps: float
    clips: list[Clip] = field(default_factory=list)
    titles: list[Title] = field(default_factory=list)
    music_path: str | None = None
    music_offset_s: float = 0.0
    director: str = "local"      # local | claude
    note: str = ""               # resume du parti pris, affiche a l'ecran

    @property
    def overlap_s(self) -> float:
        """Temps perdu dans les fondus.

        Deux plans reliés par un fondu se chevauchent : le montage dure moins
        que la somme de ses plans. Sans ce calcul, une durée cible de 30 s
        donnerait un fichier de 26 s.
        """
        return sum(
            min(c.transition_s, c.timeline_duration_s * 0.5)
            for c in self.clips[1:]
            if c.transition != "cut" and c.transition_s > 0
        )

    @property
    def duration_s(self) -> float:
        """Durée réelle du montage rendu, chevauchements déduits."""
        return sum(c.timeline_duration_s for c in self.clips) - self.overlap_s

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Edl":
        clips = [Clip(**c) for c in data.get("clips", [])]
        titles = [Title(**t) for t in data.get("titles", [])]
        known = {
            k: v
            for k, v in data.items()
            if k not in ("clips", "titles") and k in cls.__dataclass_fields__
        }
        return cls(clips=clips, titles=titles, **known)

    def validate(self) -> list[str]:
        """Verifie la coherence avant rendu. Retourne la liste des problemes.

        Un montage incoherent doit etre refuse ici, avec un message lisible,
        plutot que de faire echouer FFmpeg avec une erreur illisible apres
        plusieurs minutes d'encodage.
        """
        problems: list[str] = []
        if not self.clips:
            problems.append("le montage ne contient aucun plan")
        if self.width <= 0 or self.height <= 0:
            problems.append("dimensions de sortie invalides")
        for i, c in enumerate(self.clips, 1):
            if c.end_s <= c.start_s:
                problems.append(f"plan {i} : fin avant début ({c.start_s}→{c.end_s})")
            if c.source_duration_s < 0.15:
                problems.append(f"plan {i} : trop court ({c.source_duration_s:.2f} s)")
            if c.speed <= 0:
                problems.append(f"plan {i} : vitesse invalide ({c.speed})")
            if c.transition not in TRANSITIONS:
                problems.append(f"plan {i} : transition inconnue « {c.transition} »")
            if c.transition != "cut" and c.transition_s <= 0:
                problems.append(f"plan {i} : transition « {c.transition} » sans durée")
            # Une transition ne peut pas durer plus que le plan qu'elle entame.
            if c.transition_s >= c.timeline_duration_s:
                problems.append(
                    f"plan {i} : transition de {c.transition_s:.2f} s pour un plan "
                    f"de {c.timeline_duration_s:.2f} s"
                )
        return problems
