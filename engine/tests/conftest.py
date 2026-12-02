"""Réglages communs aux tests."""

from __future__ import annotations

import pytest

from rushcut import projects


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    """Les tests n'écrivent jamais dans la vraie liste des projets récents
    (`~/.rushcut/projets.json`) ni dans la vraie bibliothèque."""
    monkeypatch.setattr(projects, "STORE", tmp_path / "projets.json")
    monkeypatch.setattr(projects, "default_library", lambda: tmp_path / "bibliotheque")
