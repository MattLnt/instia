"""Regroupement des plans quasi identiques.

Le cas vise est celui du voyage : on refait trois fois le meme survol, deux
fois le meme passage dans la medina. Garder les trois en montage donne un reel
repetitif ; les supprimer serait brutal. Le moteur garde donc le meilleur de
chaque groupe et marque les autres `dup`, recuperables en un clic en revue.

Deux garde-fous contre les faux positifs :
  * une fenetre temporelle : deux plans ne sont rapproches que s'ils ont ete
    tournes a peu d'intervalle, sinon deux passages au meme endroit a deux
    jours d'ecart seraient fusionnes a tort ;
  * la source : un plan drone et un plan a la main du meme sujet racontent
    deux choses differentes et ne sont pas des doublons l'un de l'autre.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime


def hamming(a: str, b: str) -> int:
    """Distance entre deux empreintes perceptuelles hexadecimales."""
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except (ValueError, TypeError):
        return 64


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass
class DupGroup:
    """Un groupe de plans quasi identiques : un gagnant, des doublons."""

    winner_id: int
    winner_label: str
    duplicates: list[tuple[int, int]]  # (shot_id, distance)


def find_groups(
    shots: list[sqlite3.Row],
    *,
    hamming_max: int = 10,
    time_window_min: float = 45.0,
) -> list[DupGroup]:
    """Regroupe les plans gardes par similarite visuelle.

    Union-find simple : avec quelques milliers de plans par projet, la
    comparaison deux a deux reste instantanee et evite toute heuristique
    d'indexation dont on devrait ensuite douter.
    """
    candidates = [
        s for s in shots
        if s["phash"] and (s["user_verdict"] or s["verdict"]) == "keep"
    ]
    parent = {s["id"]: s["id"] for s in candidates}

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = root(a), root(b)
        if ra != rb:
            parent[rb] = ra

    pairs: dict[tuple[int, int], int] = {}
    window_s = time_window_min * 60.0

    for i, a in enumerate(candidates):
        ta = _parse_time(a["shot_at"])
        for b in candidates[i + 1 :]:
            if a["camera"] != b["camera"]:
                continue
            tb = _parse_time(b["shot_at"])
            if ta and tb and abs((ta - tb).total_seconds()) > window_s:
                continue
            d = hamming(a["phash"], b["phash"])
            if d <= hamming_max:
                union(a["id"], b["id"])
                pairs[(a["id"], b["id"])] = d

    clusters: dict[int, list[sqlite3.Row]] = {}
    for s in candidates:
        clusters.setdefault(root(s["id"]), []).append(s)

    groups: list[DupGroup] = []
    for members in clusters.values():
        if len(members) < 2:
            continue
        # Le gagnant est le meilleur score ; a egalite, le plus long, car il
        # laisse plus de latitude au montage.
        members.sort(key=lambda s: (-(s["score"] or 0.0), -(s["end_s"] - s["start_s"])))
        winner, *losers = members
        label = f"{winner['filename']} · plan {winner['idx']}"
        dups = []
        for loser in losers:
            key = (
                (winner["id"], loser["id"])
                if (winner["id"], loser["id"]) in pairs
                else (loser["id"], winner["id"])
            )
            dups.append((loser["id"], pairs.get(key, hamming_max)))
        groups.append(DupGroup(winner["id"], label, dups))
    return groups
