from __future__ import annotations

import pytest

from tournament.database import Repository
from tournament.service import TournamentService


@pytest.fixture
def service(tmp_path) -> TournamentService:
    return TournamentService(Repository(tmp_path / "test.db"))

