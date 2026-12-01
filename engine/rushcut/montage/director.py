"""Le realisateur : choisit les plans, leur ordre, leur duree.

Deux implementations derriere la meme interface.

  * `LocalDirector` — regles explicites, hors ligne, gratuit. Il sait caler
    les coupes sur la musique, alterner les cadrages, ouvrir sur le meilleur
    plan et ralentir le 50p. Il ne sait pas ce que les plans montrent.
  * `ClaudeDirector` — envoie la fiche texte des segments et la consigne a
    l'API Claude, qui renvoie une liste de montage structuree. Seul du texte
    circule, jamais la video.

Le choix est automatique : Claude si une cle est disponible et que l'appel
aboutit, sinon le realisateur local. Un montage sort toujours.
"""

from __future__ import annotations

import json
import os
import random
from dataclasses import dataclass
from typing import Any, Protocol

from .models import STYLES, Clip, Edl, Title
from .music import Beats


@dataclass
class Candidate:
    """Un segment propose au realisateur."""

    segment_id: int
    rush_id: int
    source: str
    start_s: float
    end_s: float
    score: float
    camera: str
    day: str | None
    shot_at: str | None
    is_slowmo: bool
    reason: str
    motion: float
    tags: list[str]

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s


@dataclass
class Brief:
    """La demande faite au realisateur."""

    name: str
    style: str
    target_duration_s: float
    width: int
    height: int
    fps: float
    instruction: str = ""
    music_path: str | None = None
    beats: Beats | None = None
    slowmo_enabled: bool = True
    titles_enabled: bool = True
    seed: int = 0


def _timeline_length(clips: list[Clip]) -> float:
    """Durée réelle d'une suite de plans, chevauchements des fondus déduits."""
    total = sum(c.timeline_duration_s for c in clips)
    overlap = sum(
        min(c.transition_s, c.timeline_duration_s * 0.5)
        for c in clips[1:]
        if c.transition != "cut" and c.transition_s > 0
    )
    return total - overlap


class Director(Protocol):
    def direct(self, brief: Brief, candidates: list[Candidate]) -> Edl: ...


# ---------------------------------------------------------------------------
# Realisateur local


class LocalDirector:
    """Montage par regles. Rapide, hors ligne, reproductible a graine egale."""

    name = "local"

    def direct(self, brief: Brief, candidates: list[Candidate]) -> Edl:
        style = STYLES.get(brief.style, STYLES["dynamique"])
        rng = random.Random(brief.seed)

        # Combien de plans faut-il ? On part d'une estimation, puis on corrige :
        # les plans sont souvent plus courts que prévu (un segment ne contient
        # pas toujours la durée demandée), et viser juste du premier coup
        # donnerait systématiquement un montage trop court.
        average = (style["clip_min_s"] + style["clip_max_s"]) / 2
        wanted = max(3, round(brief.target_duration_s / average))
        chosen: list[Candidate] = []
        clips: list[Clip] = []

        for _ in range(4):
            chosen = self._select(brief, candidates, style, rng, wanted)
            if not chosen:
                break
            clips = self._lay_out(brief, chosen, style)
            total = _timeline_length(clips)
            if total >= brief.target_duration_s * 0.92 or wanted >= len(candidates):
                break
            wanted = min(
                len(candidates),
                max(wanted + 2, int(wanted * brief.target_duration_s / max(total, 0.5))),
            )

        if not clips:
            raise ValueError("aucun segment exploitable pour ce montage")

        titles = self._titles(brief, chosen) if brief.titles_enabled else []

        return Edl(
            name=brief.name,
            style=brief.style,
            target_duration_s=brief.target_duration_s,
            width=brief.width,
            height=brief.height,
            fps=brief.fps,
            clips=clips,
            titles=titles,
            music_path=brief.music_path,
            director=self.name,
            note=self._note(brief, clips, style),
        )

    # -- choix des plans ---------------------------------------------------
    def _select(
        self,
        brief: Brief,
        candidates: list[Candidate],
        style: dict[str, Any],
        rng: random.Random,
        wanted: int,
    ) -> list[Candidate]:
        """Retient de quoi remplir la durée, en évitant la monotonie.

        Deux regles font tout le travail :
          * on ne prend jamais deux plans de suite du meme rush, sinon le
            montage donne l'impression de regarder une seule prise decoupee ;
          * a qualite voisine, on prefere varier la journee et le mouvement.
        """
        pool = sorted(candidates, key=lambda c: -c.score)
        if not pool:
            return []

        chosen: list[Candidate] = []
        last_rush: int | None = None
        last_motion = 0.0
        remaining = list(pool)

        while remaining and len(chosen) < wanted:
            best_i, best_v = None, -1e9
            for i, c in enumerate(remaining[:40]):  # fenetre courte : on reste glouton
                value = c.score
                if c.rush_id == last_rush:
                    value -= 45.0        # jamais deux plans d'affilee du meme rush
                # Alterner les energies : apres un plan posé, un plan qui bouge.
                value += min(abs(c.motion - last_motion), 40.0) * 0.25
                if any(c.day and c.day == d.day for d in chosen[-2:]):
                    value -= 4.0
                value += rng.uniform(0, 2.0)  # depart les ex aequo
                if value > best_v:
                    best_i, best_v = i, value
            if best_i is None:
                break
            pick = remaining.pop(best_i)
            chosen.append(pick)
            last_rush, last_motion = pick.rush_id, pick.motion

        # Le style « récap » raconte le voyage dans l'ordre.
        if brief.style == "recap":
            chosen.sort(key=lambda c: (c.shot_at or "", c.start_s))
        else:
            chosen = self._open_strong(chosen)
        return chosen

    @staticmethod
    def _open_strong(chosen: list[Candidate]) -> list[Candidate]:
        """Place le meilleur plan en ouverture : les deux premieres secondes
        decident si le reel est regarde jusqu'au bout."""
        if len(chosen) < 2:
            return chosen
        best = max(range(len(chosen)), key=lambda i: chosen[i].score)
        order = [chosen[best]] + [c for i, c in enumerate(chosen) if i != best]
        return order

    # -- mise en place sur la timeline -------------------------------------
    def _lay_out(
        self, brief: Brief, chosen: list[Candidate], style: dict[str, Any]
    ) -> list[Clip]:
        """Donne a chaque plan sa duree, sa vitesse et sa transition."""
        beats = brief.beats
        clips: list[Clip] = []
        timeline = 0.0
        slowmo_budget = (
            round(len(chosen) * style["slowmo_share"]) if brief.slowmo_enabled else 0
        )

        for i, c in enumerate(chosen):
            if timeline >= brief.target_duration_s:
                break

            # Ralenti sur les plans 50p, places sur les moments calmes.
            speed = 1.0
            if slowmo_budget > 0 and c.is_slowmo:
                speed = 0.5
                slowmo_budget -= 1

            wanted = self._clip_length(brief, style, timeline, beats)
            # La durée sur la timeline est bornée par ce que le plan contient.
            available = c.duration_s / speed
            length = min(wanted, available)
            length = min(length, brief.target_duration_s - timeline)
            if length < 0.4:
                continue

            transition, t_len = self._transition(style, i, length)
            clips.append(
                Clip(
                    segment_id=c.segment_id,
                    rush_id=c.rush_id,
                    source=c.source,
                    start_s=round(c.start_s, 3),
                    end_s=round(c.start_s + length * speed, 3),
                    speed=speed,
                    transition=transition,
                    transition_s=t_len,
                    why=self._why(c, speed, i),
                )
            )
            # Un fondu fait se chevaucher deux plans : il rend du temps au
            # montage, et il faut en tenir compte pour atteindre la durée visée.
            timeline += length - min(t_len, length * 0.5)

        return clips

    def _clip_length(
        self,
        brief: Brief,
        style: dict[str, Any],
        at_s: float,
        beats: Beats | None,
    ) -> float:
        """Duree d'un plan, calee sur la musique si on en a une."""
        lo, hi = style["clip_min_s"], style["clip_max_s"]

        if beats is not None:
            # On coupe sur la pulsation suivante qui tombe dans la fourchette.
            target = beats.next_beat(at_s + lo)
            if target is not None and target - at_s <= hi * 1.5:
                return max(lo, target - at_s)

        # Sans musique : accélération progressive, comme un montage qui monte.
        progress = at_s / max(brief.target_duration_s, 1e-6)
        return hi - (hi - lo) * min(progress, 1.0)

    @staticmethod
    def _transition(style: dict[str, Any], index: int, length: float) -> tuple[str, float]:
        if index == 0:
            return "cut", 0.0
        base = style["transition"]
        if base == "cut":
            return "cut", 0.0
        # Un fondu ne doit jamais manger plus du tiers du plan.
        return base, round(min(0.5, length / 3), 2)

    @staticmethod
    def _why(c: Candidate, speed: float, index: int) -> str:
        bits = []
        if index == 0:
            bits.append("ouverture sur le meilleur plan")
        if speed < 1.0:
            bits.append("ralenti sur un plan 50p")
        bits.append(c.reason or "plan retenu")
        if c.tags:
            bits.append(", ".join(c.tags[:2]))
        return " · ".join(bits)

    @staticmethod
    def _titles(brief: Brief, chosen: list[Candidate]) -> list[Title]:
        """Un titre d'ouverture, discret, dans l'esprit des covers."""
        if not chosen:
            return []
        return [Title(text=brief.name, subtitle=chosen[0].day or "", at_s=0.4,
                      duration_s=2.2)]

    @staticmethod
    def _note(brief: Brief, clips: list[Clip], style: dict[str, Any]) -> str:
        total = sum(c.timeline_duration_s for c in clips)
        slow = sum(1 for c in clips if c.speed < 1.0)
        bits = [
            f"{len(clips)} plans, {total:.1f} s",
            style["desc"],
        ]
        if slow:
            bits.append(f"{slow} ralenti{'s' if slow > 1 else ''}")
        if brief.beats:
            bits.append(f"coupes calées sur {brief.beats.bpm:g} BPM")
        return " · ".join(bits)


# ---------------------------------------------------------------------------
# Realisateur Claude


SYSTEM_PROMPT = """Tu es monteur vidéo. On te donne la liste des plans \
disponibles d'un tournage, et une demande. Tu renvoies une liste de montage.

Règles de montage à respecter :
- Les deux premières secondes décident si la vidéo est regardée : ouvre fort.
- N'enchaîne jamais deux plans du même fichier source.
- Alterne les énergies : après un plan posé, un plan qui bouge.
- Les plans marqués ralenti_possible peuvent être passés en speed 0.5.
- Respecte la durée cible à 10 % près.
- Un plan dure entre 0,6 et 5 secondes.

Réponds UNIQUEMENT par un objet JSON de cette forme, sans texte autour :
{
  "note": "une phrase sur le parti pris",
  "plans": [
    {"segment_id": 12, "duree_s": 1.8, "speed": 1.0, "transition": "cut",
     "pourquoi": "ouverture, plan le plus net"}
  ]
}
transition vaut "cut", "fade", "fadeblack", "wipeleft", "slideup" ou "zoom"."""


class ClaudeDirector:
    """Realisateur confie a l'API Claude. Seul du texte est envoye."""

    name = "claude"

    def __init__(self, api_key: str, model: str = "claude-sonnet-5") -> None:
        self.api_key = api_key
        self.model = model

    @staticmethod
    def available() -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    @classmethod
    def from_env(cls) -> "ClaudeDirector | None":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            return None
        return cls(key, os.environ.get("RUSHCUT_CLAUDE_MODEL", "claude-sonnet-5"))

    def direct(self, brief: Brief, candidates: list[Candidate]) -> Edl:
        import anthropic

        by_id = {c.segment_id: c for c in candidates}
        payload = self._user_prompt(brief, candidates)

        client = anthropic.Anthropic(api_key=self.api_key)
        message = client.messages.create(
            model=self.model,
            max_tokens=4000,
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": payload}],
        )
        text = "".join(
            block.text for block in message.content if block.type == "text"
        )
        data = _extract_json(text)

        clips: list[Clip] = []
        for i, item in enumerate(data.get("plans", [])):
            cand = by_id.get(item.get("segment_id"))
            if cand is None:
                continue  # Claude a cité un plan qui n'existe pas : on l'ignore
            speed = float(item.get("speed", 1.0)) or 1.0
            if not cand.is_slowmo:
                speed = 1.0  # pas de ralenti sur du 25p : ça saccade
            wanted = float(item.get("duree_s", 2.0))
            length = min(wanted, cand.duration_s / speed)
            if length < 0.4:
                continue
            transition = str(item.get("transition", "cut"))
            t_len = 0.0 if transition == "cut" or i == 0 else min(0.5, length / 3)
            clips.append(
                Clip(
                    segment_id=cand.segment_id,
                    rush_id=cand.rush_id,
                    source=cand.source,
                    start_s=round(cand.start_s, 3),
                    end_s=round(cand.start_s + length * speed, 3),
                    speed=speed,
                    transition="cut" if i == 0 else transition,
                    transition_s=round(t_len, 2),
                    why=str(item.get("pourquoi", "")),
                )
            )

        if not clips:
            raise ValueError("le réalisateur n'a proposé aucun plan utilisable")

        opening = by_id.get(clips[0].segment_id)
        titles = (
            [
                Title(
                    text=brief.name,
                    subtitle=(opening.day if opening else "") or "",
                    at_s=0.4,
                    duration_s=2.2,
                )
            ]
            if brief.titles_enabled
            else []
        )
        return Edl(
            name=brief.name,
            style=brief.style,
            target_duration_s=brief.target_duration_s,
            width=brief.width,
            height=brief.height,
            fps=brief.fps,
            clips=clips,
            titles=titles,
            music_path=brief.music_path,
            director=self.name,
            note=str(data.get("note", "")),
        )

    @staticmethod
    def _user_prompt(brief: Brief, candidates: list[Candidate]) -> str:
        """La fiche texte envoyee a Claude. Jamais de video, jamais de chemin
        absolu : seulement ce qui sert a monter."""
        lines = [
            f"Demande : {brief.instruction or 'montage ' + brief.style}",
            f"Format : {brief.width}×{brief.height}, durée cible "
            f"{brief.target_duration_s:.0f} s, style {brief.style}.",
        ]
        if brief.beats:
            lines.append(
                f"Musique : {brief.beats.bpm:g} BPM"
                + (f", montée à {brief.beats.build_s:.0f} s" if brief.beats.build_s else "")
            )
        lines.append("")
        lines.append("Plans disponibles :")
        # On plafonne la liste : au-dela, on paie des jetons pour des plans
        # que le monteur n'utilisera pas.
        best = sorted(candidates, key=lambda c: -c.score)[:120]
        for c in best:
            tags = f", {', '.join(c.tags[:3])}" if c.tags else ""
            lines.append(
                f"- id {c.segment_id} | {c.duration_s:.1f} s | score {c.score:.0f} "
                f"| {c.camera}{' 50p' if c.is_slowmo else ''} | {c.day or '?'} "
                f"| mouvement {c.motion:.0f}/100 | {c.reason}{tags}"
            )
        return "\n".join(lines)


def _extract_json(text: str) -> dict[str, Any]:
    """Recupere l'objet JSON, meme entoure de texte ou d'une cloture markdown."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("```")[1]
        if text.startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("réponse du réalisateur illisible : pas de JSON")
    return json.loads(text[start : end + 1])


# ---------------------------------------------------------------------------


def pick_director(prefer: str = "auto") -> tuple[Director, str]:
    """Choisit le realisateur. Retourne (realisateur, raison du choix)."""
    if prefer == "local":
        return LocalDirector(), "réalisateur local demandé"
    claude = ClaudeDirector.from_env()
    if claude is None:
        if prefer == "claude":
            return LocalDirector(), (
                "ANTHROPIC_API_KEY absente : repli sur le réalisateur local"
            )
        return LocalDirector(), "pas de clé API : réalisateur local"
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return LocalDirector(), (
            "paquet anthropic non installé : repli sur le réalisateur local"
        )
    return claude, "réalisateur Claude"


def direct(
    brief: Brief, candidates: list[Candidate], prefer: str = "auto"
) -> tuple[Edl, str]:
    """Produit un montage, en retombant sur le local si Claude echoue.

    Un montage sort toujours : une panne reseau ou une reponse mal formee ne
    doit pas laisser l'utilisateur sans resultat.
    """
    director, why = pick_director(prefer)
    try:
        return director.direct(brief, candidates), why
    except Exception as exc:  # noqa: BLE001
        if isinstance(director, LocalDirector):
            raise
        return (
            LocalDirector().direct(brief, candidates),
            f"réalisateur Claude indisponible ({exc}) : montage local",
        )
