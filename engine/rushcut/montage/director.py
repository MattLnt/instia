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
from dataclasses import dataclass, replace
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
    fps: float = 0.0
    width: int = 0
    height: int = 0
    profile: str = "rec709"
    camera_model: str = ""

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    def slowmo_speed(self, out_fps: float) -> float:
        """Vitesse d'un vrai ralenti, sans interpolation : chaque image source
        devient une image de sortie. 60p vers 30p = 0.5 ; 120p = 0.25.

        Retourne 1.0 si le rush n'est pas tourné assez vite — un ralenti
        obtenu en dupliquant des images saccade, et se voit tout de suite.
        """
        if not self.is_slowmo or self.fps < out_fps * 1.6:
            return 1.0
        return round(max(0.25, min(1.0, out_fps / self.fps)), 3)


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
    # Décalage de départ dans la musique ; `beats` est alors déjà exprimé en
    # temps de montage (0 = première image du reel).
    music_offset_s: float = 0.0
    place: str = ""              # titre de lieu ; vide = nom du projet si titres
    kenburns_enabled: bool = True
    # Énergie voulue : -1 = plans calmes privilégiés, +1 = plans qui bougent.
    # C'est ce que règle une demande comme « refais avec des plans plus calmes ».
    energy: float = 0.0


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
        # Durée maximale réelle d'un plan : en temps musicaux s'il y a un tempo.
        if brief.beats is not None and brief.beats.bpm:
            max_len = style.get("beats", (2, 2))[1] * 60.0 / brief.beats.bpm
        else:
            max_len = float(style["clip_max_s"])
        candidates = self._expand(candidates, max_len, brief.target_duration_s)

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
            if total >= brief.target_duration_s * 0.98 or wanted >= len(candidates):
                break
            wanted = min(
                len(candidates),
                max(wanted + 2, int(wanted * brief.target_duration_s / max(total, 0.5))),
            )

        if not clips:
            raise ValueError("aucun segment exploitable pour ce montage")

        titles = self._titles(brief, chosen) if brief.titles_enabled else []
        preset = style.get("preset") or {}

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
            music_offset_s=brief.music_offset_s,
            director=self.name,
            note=self._note(brief, clips, style),
            look=dict(preset.get("couleur") or {}),
            finish=dict(preset.get("finitions") or {}),
            place=brief.place,
        )

    # -- choix des plans ---------------------------------------------------
    @staticmethod
    def _expand(
        candidates: list[Candidate], max_len: float, target_s: float
    ) -> list[Candidate]:
        """Découpe les longs segments en plusieurs passages utilisables.

        Un segment de 8 s d'un beau plan de drone contient souvent deux ou
        trois moments distincts. Quand la matière manque pour remplir la
        durée, on peut y revenir plus loin dans le montage, sur un autre
        passage — jamais deux fois de suite, la règle du rush voisin
        s'applique toujours. Chaque passage supplémentaire est pénalisé, pour
        qu'un segment frais passe toujours avant.
        """
        # Assez de segments distincts : inutile de revenir sur un plan.
        if len(candidates) * max_len >= target_s * 2.5:
            return candidates
        # Écart entre deux passages : un plan entier plus une marge, pour ne
        # jamais remontrer les mêmes images.
        step = max_len + 0.3
        out: list[Candidate] = []
        for c in candidates:
            parts = min(int(c.duration_s // step), 4)
            if parts < 2:
                out.append(c)
                continue
            # Chaque passage a sa propre fenêtre, sans recouvrement : même un
            # plan allongé en fin de montage ne déborde pas sur le suivant.
            for k in range(parts):
                start = c.start_s + k * step
                end = c.end_s if k == parts - 1 else start + step - 0.3
                if end - start < 0.8:
                    break
                out.append(replace(
                    c, start_s=round(start, 3), end_s=round(end, 3),
                    score=c.score - 12.0 * k,
                    reason=c.reason if k == 0 else (
                        f"{c.reason} (autre passage)" if c.reason else "autre passage"
                    ),
                ))
        return out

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
                # Énergie demandée : favorise les plans calmes ou agités.
                value += brief.energy * min(c.motion, 60.0) * 0.5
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

        # Un style chronologique (« récap ») raconte le voyage dans l'ordre.
        if style.get("chronological") or brief.style == "recap":
            chosen.sort(key=lambda c: (c.shot_at or "", c.start_s))
        else:
            chosen = self._close_calm(self._open_strong(chosen))
            chosen = self._no_same_rush_adjacent(chosen)
        return chosen

    @staticmethod
    def _hook_value(c: Candidate) -> float:
        """Ce qui fait un bon plan d'ouverture : la qualité, et du mouvement.
        Un plan fixe, même parfait, retient moins l'œil dans la première
        seconde qu'un plan qui bouge."""
        return c.score + min(c.motion, 60.0) * 0.35

    @classmethod
    def _open_strong(cls, chosen: list[Candidate]) -> list[Candidate]:
        """Place le plan le plus accrocheur en ouverture : la première seconde
        décide si le reel est regardé jusqu'au bout."""
        if len(chosen) < 2:
            return chosen
        best = max(range(len(chosen)), key=lambda i: cls._hook_value(chosen[i]))
        return [chosen[best]] + [c for i, c in enumerate(chosen) if i != best]

    @staticmethod
    def _close_calm(chosen: list[Candidate]) -> list[Candidate]:
        """Termine sur un plan calme et beau : le fondu au noir final se pose
        mieux sur un plan posé que sur un plan qui bouge."""
        if len(chosen) < 3:
            return chosen
        body = chosen[1:]
        median = sorted(c.score for c in body)[len(body) // 2]
        good = [c for c in body if c.score >= median] or body
        calm = min(good, key=lambda c: (c.motion, -c.score))
        rest = [c for c in body if c is not calm]
        return [chosen[0], *rest, calm]

    @staticmethod
    def _no_same_rush_adjacent(chosen: list[Candidate]) -> list[Candidate]:
        """Répare l'ordre si l'ouverture ou la fin ont collé deux plans du même
        rush : on échange avec le premier plan compatible du milieu."""
        out = list(chosen)
        last = len(out) - 1

        def fits(k: int, c: Candidate) -> bool:
            left = k == 0 or out[k - 1].rush_id != c.rush_id
            right = k == last or out[k + 1].rush_id != c.rush_id
            return left and right

        for i in range(1, len(out)):
            if out[i].rush_id != out[i - 1].rush_id:
                continue
            # On ne déplace ni l'ouverture ni le plan de fin : on bouge le
            # plan du milieu concerné par le doublon.
            k = i if i < last else i - 1
            if k <= 0:
                continue
            for j in range(1, last):
                if j == k:
                    continue
                a, b = out[j], out[k]
                out[k], out[j] = a, b
                if fits(k, a) and fits(j, b):
                    break
                out[k], out[j] = b, a  # échange annulé
        return out

    # -- mise en place sur la timeline -------------------------------------
    def _lay_out(
        self, brief: Brief, chosen: list[Candidate], style: dict[str, Any]
    ) -> list[Clip]:
        """Donne a chaque plan sa duree, sa vitesse, sa transition et son zoom.

        Avec une musique, chaque coupe tombe sur un temps : un plan dure un
        nombre entier de pulsations, choisi dans la fourchette du style
        (`beats_par_plan`). Les plans qui bougent prennent le bas de la
        fourchette, les plans posés le haut — c'est ce qui donne de la
        respiration au montage au lieu d'un métronome.
        """
        beats = brief.beats
        grid = self._timeline_beats(beats, brief.target_duration_s)
        b_lo, b_hi = style.get("beats", (2, 2))
        rng = random.Random(brief.seed * 31 + 7)

        clips: list[Clip] = []
        timeline = 0.0
        slowmo_budget = (
            round(len(chosen) * style["slowmo_share"]) if brief.slowmo_enabled else 0
        )
        kb = float(style.get("ken_burns", 0.0)) if brief.kenburns_enabled else 0.0
        punch = float(style.get("zoom_punch", 0.0)) if brief.kenburns_enabled else 0.0
        downbeats = set(round(b, 3) for b in self._timeline_downbeats(beats))

        # Le dernier plan choisi (le plan calme) est réservé pour la fin : on
        # arrête le corps du montage assez tôt pour lui laisser sa place, au
        # lieu de le perdre parce que la durée est atteinte avant lui.
        order = list(chosen)
        reserve = 0.0
        if len(order) >= 3:
            if grid and beats is not None and beats.bpm:
                reserve = b_hi * 60.0 / beats.bpm
            else:
                reserve = float(style["clip_max_s"])
            final = order[-1]
            reserve = min(reserve, final.duration_s / max(final.slowmo_speed(brief.fps), 0.25))
        last_index = len(order) - 1
        sources: list[Candidate] = []   # le candidat d'origine de chaque plan
        prev_tail = 0.0
        # Durée des fondus : celle du style, mais jamais plus de la moitié du
        # plus court créneau possible (sinon deux fondus se chevaucheraient).
        fade_len = 0.0
        if style["transition"] != "cut":
            shortest = (
                b_lo * 60.0 / beats.bpm if grid and beats is not None and beats.bpm
                else float(style["clip_min_s"])
            )
            fade_len = min(float(style.get("transition_s") or 0.5), shortest / 2)

        for i, c in enumerate(order):
            remaining = brief.target_duration_s - timeline
            is_final = i == last_index
            if reserve and not is_final and remaining <= reserve + 0.35:
                continue  # place gardée pour le plan de fin
            if remaining < 0.35:
                break

            # Vrai ralenti uniquement sur les rushs tournés vite (50/60/120p).
            speed = 1.0
            if slowmo_budget > 0 and i > 0:
                s = c.slowmo_speed(brief.fps) if c.fps else (0.5 if c.is_slowmo else 1.0)
                if s < 1.0:
                    speed = s
                    slowmo_budget -= 1

            available = c.duration_s / speed
            is_last = is_final or (not reserve and remaining <= style["clip_max_s"] * 1.2)
            # Avec des fondus, la coupe (le début du fondu) tombe sur le temps,
            # et le plan se prolonge de `tail` sous le fondu du plan suivant.
            tail = 0.0 if is_last else fade_len
            if is_final and len(order) >= 3:
                # Le plan de fin court jusqu'au bout : la fin du reel est la
                # dernière « coupe », et le fondu au noir s'y pose.
                slot = remaining
            elif grid:
                slot = self._beat_length(
                    grid, timeline, c, (b_lo, b_hi), available - tail, rng,
                    first=not clips, last=is_last,
                )
            else:
                slot = self._free_length(brief, style, timeline, not clips, is_last)
            slot = min(slot, remaining, available)
            tail = max(0.0, min(tail, available - slot))
            if slot < 0.4:
                continue
            length = slot + tail

            if clips and prev_tail > 0.05:
                transition, t_len = style["transition"], round(prev_tail, 3)
            else:
                transition, t_len = "cut", 0.0
            zoom0, zoom1, is_punch = 1.0, 1.0, False
            if punch > 0 and round(timeline, 3) in downbeats and i > 0:
                zoom0, zoom1, is_punch = 1.0, 1.0 + punch, True
            elif kb > 0:
                # On alterne avant / arrière : deux zooms avant de suite donnent
                # le mal de mer, l'alternance donne une respiration.
                amp = kb * (1.25 if speed < 1.0 else 1.0)
                zoom0, zoom1 = (1.0, 1.0 + amp) if i % 2 == 0 else (1.0 + amp, 1.0)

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
                    why=self._why(c, speed, i, i == last_index),
                    zoom0=round(zoom0, 4),
                    zoom1=round(zoom1, 4),
                    punch=is_punch,
                    src_fps=c.fps,
                    src_w=c.width,
                    src_h=c.height,
                    profile=c.profile,
                    camera_model=c.camera_model,
                )
            )
            # La coupe suivante tombe à la fin du créneau, sur un temps.
            timeline += slot
            prev_tail = tail
            sources.append(c)

        # Une queue de fondu sans plan suivant allongerait le reel : on la retire.
        if clips and prev_tail > 0:
            last = clips[-1]
            last.end_s = round(last.end_s - prev_tail * last.speed, 3)

        # La place réservée au plan de fin laisse parfois quelques dixièmes
        # manquants : le dernier plan les comble, dans la limite de ce que
        # contient son segment.
        deficit = brief.target_duration_s - _timeline_length(clips)
        if clips and deficit > 0.03:
            last, src = clips[-1], sources[-1]
            new_end = min(src.end_s, last.end_s + deficit * last.speed)
            last.end_s = round(max(last.end_s, new_end), 3)
        return clips

    @staticmethod
    def _timeline_beats(beats: Beats | None, duration_s: float) -> list[float]:
        """Les pulsations en temps de montage, de 0 à la fin visée (+ marge)."""
        if beats is None:
            return []
        return [b for b in beats.beats_s if 0.0 < b <= duration_s + 4.0]

    @staticmethod
    def _timeline_downbeats(beats: Beats | None) -> list[float]:
        return [] if beats is None else [b for b in beats.downbeats_s if b >= 0.0]

    @staticmethod
    def _beat_length(
        grid: list[float],
        at_s: float,
        c: Candidate,
        span: tuple[int, int],
        available: float,
        rng: random.Random,
        *,
        first: bool,
        last: bool,
    ) -> float:
        """Durée d'un plan en nombre entier de pulsations.

        Le plan d'ouverture est court (bas de la fourchette) : l'accroche doit
        tomber dans la première seconde, puis le montage s'installe. Le plan
        de fin prend le haut de la fourchette pour laisser respirer le fondu.
        """
        lo, hi = span
        nxt = [b for b in grid if b > at_s + 0.12]
        if not nxt:
            return available
        if first:
            n = lo
        elif last:
            n = hi
        else:
            # Mouvement fort -> plan court ; plan posé -> plan long.
            calm = 1.0 - min(c.motion, 60.0) / 60.0
            n = lo + round((hi - lo) * (0.6 * calm + 0.4 * rng.random()))
        n = max(1, min(n, len(nxt)))
        # Si le segment est trop court pour n temps, on descend d'un temps à la
        # fois : couper sur un temps plus tôt vaut mieux que couper à côté.
        while n > 1 and nxt[n - 1] - at_s > available + 1e-3:
            n -= 1
        return nxt[n - 1] - at_s

    @staticmethod
    def _free_length(
        brief: Brief, style: dict[str, Any], at_s: float, first: bool, last: bool
    ) -> float:
        """Durée d'un plan sans musique : accélération progressive, comme un
        montage qui monte, avec une ouverture vive et une fin posée."""
        lo, hi = style["clip_min_s"], style["clip_max_s"]
        if first:
            return lo
        if last:
            return hi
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
        wanted = float(style.get("transition_s") or 0.5)
        return base, round(min(wanted, length / 3), 2)

    @staticmethod
    def _why(c: Candidate, speed: float, index: int, last: bool = False) -> str:
        bits = []
        if index == 0:
            bits.append("ouverture : plan le plus accrocheur")
        if last:
            bits.append("fin : plan calme pour le fondu")
        if speed < 1.0:
            bits.append(f"ralenti réel ×{speed:g} ({c.fps:g} i/s)" if c.fps else "ralenti")
        bits.append(c.reason or "plan retenu")
        if c.tags:
            bits.append(", ".join(c.tags[:2]))
        return " · ".join(bits)

    @staticmethod
    def _titles(brief: Brief, chosen: list[Candidate]) -> list[Title]:
        """Un titre de lieu discret, qui apparaît après l'accroche."""
        if not chosen:
            return []
        text = brief.place or brief.name
        subtitle = "" if brief.place else (chosen[0].day or "")
        return [Title(text=text, subtitle=subtitle, at_s=0.6, duration_s=2.6)]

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
