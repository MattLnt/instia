"""Reglages du moteur de tri.

Un projet = un dossier de rushs + une base SQLite + un cache de proxys.
Les reglages sont serialises dans la base pour que l'analyse soit reproductible
et pour qu'on sache, en revue, avec quels seuils une decision a ete prise.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".mkv", ".m4v", ".avi", ".mts", ".m2ts", ".insv", ".lrf",
}

# Les .lrf sont les proxys bas debit que les drones DJI ecrivent a cote du
# fichier principal : jamais a indexer comme un rush a part entiere.
SIDECAR_EXTENSIONS = {".lrf", ".srt", ".wav"}


@dataclass(frozen=True)
class Severity:
    """Un niveau de severite du nettoyage (etape 1 de l'ecran de tri)."""

    name: str
    label: str
    hint: str
    # Seuils de rejet : en dessous de `sharpness_min`, le plan est juge flou.
    sharpness_min: float
    # Part de pixels brules (>= 250) au-dela de laquelle le plan est rejete.
    clipping_max: float
    # Part de pixels bouches (<= 5). Volontairement tolerant : une scene de
    # nuit ou un contre-jour ont legitimement beaucoup de noir absolu, et un
    # seuil serre rejetterait les plus belles images de fin de journee.
    dark_max: float
    shake_max: float


SEVERITIES: dict[str, Severity] = {
    "souple": Severity(
        name="souple",
        label="Souple",
        hint="ne jette que l'inutilisable",
        sharpness_min=18.0,
        clipping_max=0.18,
        dark_max=0.10,
        shake_max=0.075,
    ),
    "equilibre": Severity(
        name="equilibre",
        label="Équilibré",
        hint="recommandé",
        sharpness_min=34.0,
        clipping_max=0.10,
        dark_max=0.06,
        shake_max=0.048,
    ),
    "strict": Severity(
        name="strict",
        label="Strict",
        hint="ne garde que le très propre",
        sharpness_min=55.0,
        clipping_max=0.06,
        dark_max=0.035,
        shake_max=0.032,
    ),
}

DEFAULT_SEVERITY = "equilibre"


@dataclass
class Weights:
    """Ponderation du score composite d'un plan, sur 100."""

    sharpness: float = 30.0
    stability: float = 25.0
    exposure: float = 20.0
    composition: float = 15.0
    motion: float = 10.0

    def total(self) -> float:
        return sum(getattr(self, f.name) for f in fields(self))


@dataclass
class Settings:
    """Tous les reglages d'analyse d'un projet."""

    # --- Nettoyage -------------------------------------------------------
    cleanup_enabled: bool = True
    severity: str = DEFAULT_SEVERITY

    # Rognage automatique du debut / fin de prise : les premieres et dernieres
    # fractions de seconde d'un rush contiennent presque toujours le geste
    # d'appui sur REC (secousse, cadrage qui cherche).
    trim_rec_head_s: float = 0.6
    trim_rec_tail_s: float = 0.4

    # --- Detection de plans ----------------------------------------------
    # Seuil de difference HSV moyenne entre deux images echantillonnees.
    shot_threshold: float = 30.0
    # Un plan plus court que ca n'est pas exploitable en montage.
    shot_min_duration_s: float = 1.2
    # Duree minimale pour qu'un segment survive au nettoyage.
    segment_min_duration_s: float = 2.0
    # Duree maximale d'un segment retenu.
    segment_max_duration_s: float = 8.0
    # Une longue prise continue contient plusieurs bons moments distincts : on
    # en extrait plusieurs segments, et pas seulement le meilleur. Sans ca, une
    # prise de 3 minutes ne donnerait que 8 secondes exploitables.
    max_segments_per_shot: int = 4
    # Un segment est ouvert tous les N secondes de matiere utilisable.
    segment_every_s: float = 20.0
    # Silence impose entre deux segments d'un meme plan, pour qu'ils ne se
    # ressemblent pas et qu'une coupe reste possible entre les deux.
    segment_gap_s: float = 1.5

    # --- Echantillonnage de l'analyse ------------------------------------
    # Images par seconde decodees pour l'analyse. 8 est un bon compromis :
    # assez dense pour detecter les coupes, assez leger pour tenir 200 Go.
    analysis_fps: float = 8.0
    analysis_width: int = 480
    analysis_height: int = 270
    # Decodage accelere par le GPU. Desactive par defaut : plus robuste sur
    # les codecs exotiques, et le goulot est de toute facon le disque.
    hwaccel: str | None = None

    # --- Ralentis ---------------------------------------------------------
    # Les plans tournes a >= 45 fps sont candidats au ralenti et gardes entiers.
    slowmo_fps_threshold: float = 45.0
    keep_slowmo_whole: bool = True

    # --- Doublons ---------------------------------------------------------
    dedupe_enabled: bool = True
    # Distance de Hamming maximale entre deux empreintes pour parler de doublon.
    dedupe_hamming_max: int = 10
    # Deux plans ne sont consideres comme doublons que s'ils ont ete tournes
    # dans la meme fenetre de temps (en minutes). Evite de rapprocher deux
    # passages au meme endroit a deux jours d'intervalle.
    dedupe_time_window_min: float = 45.0

    # --- Proxys -----------------------------------------------------------
    proxy_enabled: bool = True
    proxy_height: int = 720
    proxy_crf: int = 23
    # Encodeur de proxy : "auto" choisit NVENC si disponible, sinon x264.
    proxy_encoder: str = "auto"

    weights: Weights = field(default_factory=Weights)

    # ---------------------------------------------------------------------
    @property
    def sev(self) -> Severity:
        return SEVERITIES[self.severity]

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "Settings":
        data = json.loads(raw)
        weights = Weights(**data.pop("weights", {}))
        known = {f.name for f in fields(cls)} - {"weights"}
        return cls(weights=weights, **{k: v for k, v in data.items() if k in known})


@dataclass(frozen=True)
class Project:
    """Emplacements sur disque d'un projet."""

    root: Path

    @property
    def rushcut_dir(self) -> Path:
        return self.root / ".rushcut"

    @property
    def db_path(self) -> Path:
        return self.rushcut_dir / "index.db"

    @property
    def proxy_dir(self) -> Path:
        return self.rushcut_dir / "proxies"

    @property
    def thumb_dir(self) -> Path:
        return self.rushcut_dir / "thumbs"

    def ensure_dirs(self) -> None:
        for d in (self.rushcut_dir, self.proxy_dir, self.thumb_dir):
            d.mkdir(parents=True, exist_ok=True)
