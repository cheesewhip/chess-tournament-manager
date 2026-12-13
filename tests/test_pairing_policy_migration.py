from __future__ import annotations

import sqlite3

from tournament.database import LATEST_SCHEMA_VERSION, Repository
from tournament.models import PlayerInput
from tournament.service import TournamentService


def test_v1_database_uses_score_first_without_losing_event_data(tmp_path):
    database_path = tmp_path / "legacy-v1.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Existing Event", 5)
    player = service.register_player(
        tournament.id,
        PlayerInput("Existing Player", 1800, "99112233", False),
    )

    with sqlite3.connect(database_path) as connection:
        connection.execute("ALTER TABLE tournaments DROP COLUMN pairing_policy")
        connection.execute("PRAGMA user_version = 1")

    migrated = TournamentService(Repository(database_path))
    restored = migrated.get_tournament(tournament.id)
    restored_players = migrated.players(tournament.id, active_only=False)

    assert restored.name == "Existing Event"
    assert restored.number_of_rounds == 5
    assert restored.pairing_policy == "score_first"
    assert [(item.id, item.name, item.rating) for item in restored_players] == [
        (player.id, "Existing Player", 1800)
    ]
    with sqlite3.connect(database_path) as connection:
        assert (
            connection.execute("PRAGMA user_version").fetchone()[0]
            == LATEST_SCHEMA_VERSION
        )
        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info(pairings)")
        }
        assert {
            "played_before_forfeit",
            "original_played_before_forfeit",
        } <= columns
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_v2_pairings_gain_played_forfeit_fields_without_losing_results(tmp_path):
    database_path = tmp_path / "legacy-v2.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Existing Results", 2)
    for number, rating in enumerate((1900, 1700), start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"9922000{number}", False),
        )
    service.generate_first_round(tournament.id)
    pairing = service.pairings(tournament.id, 1)[0]
    service.save_results(tournament.id, {pairing.id: "white_forfeit_win"})

    with sqlite3.connect(database_path) as connection:
        connection.executescript(
            """
            PRAGMA foreign_keys = OFF;
            DROP TRIGGER IF EXISTS byes_no_pairing_insert;
            DROP TRIGGER IF EXISTS pairings_no_assignment_conflict_insert;
            CREATE TABLE pairings_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                round_number INTEGER NOT NULL CHECK (round_number >= 1),
                board_number INTEGER NOT NULL CHECK (board_number >= 1),
                white_player_id INTEGER NOT NULL REFERENCES players(id),
                black_player_id INTEGER NOT NULL REFERENCES players(id),
                result TEXT NOT NULL DEFAULT 'pending'
                    CHECK (result IN ('pending', 'white_win', 'draw', 'black_win')),
                result_type TEXT NOT NULL DEFAULT 'played'
                    CHECK (result_type IN ('played', 'forfeit')),
                original_result TEXT
                    CHECK (original_result IN ('pending', 'white_win', 'draw', 'black_win')),
                original_result_type TEXT
                    CHECK (original_result_type IN ('played', 'forfeit')),
                updated_at TEXT,
                CHECK (white_player_id <> black_player_id),
                UNIQUE (tournament_id, round_number, board_number),
                UNIQUE (tournament_id, round_number, white_player_id),
                UNIQUE (tournament_id, round_number, black_player_id)
            );
            INSERT INTO pairings_v2 (
                id, tournament_id, round_number, board_number,
                white_player_id, black_player_id, result, result_type,
                original_result, original_result_type, updated_at
            )
            SELECT id, tournament_id, round_number, board_number,
                   white_player_id, black_player_id, result, result_type,
                   original_result, original_result_type, updated_at
            FROM pairings;
            DROP TABLE pairings;
            ALTER TABLE pairings_v2 RENAME TO pairings;
            PRAGMA user_version = 2;
            """
        )

    migrated = TournamentService(Repository(database_path))
    restored = migrated.pairings(tournament.id, 1)[0]

    assert restored.id == pairing.id
    assert (restored.result, restored.result_type) == ("white_win", "forfeit")
    assert restored.played_before_forfeit is False
    assert restored.original_played_before_forfeit is False
    assert all(
        history.white_games == history.black_games == 0
        for history in migrated.color_histories(tournament.id)
    )
    with sqlite3.connect(database_path) as connection:
        assert (
            connection.execute("PRAGMA user_version").fetchone()[0]
            == LATEST_SCHEMA_VERSION
        )
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

