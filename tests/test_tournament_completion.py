from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tournament.database import LATEST_SCHEMA_VERSION, Repository
from tournament.models import PlayerInput, PlayerUpdate
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


def register_players(service: TournamentService, tournament_id: int):
    return [
        service.register_player(
            tournament_id,
            PlayerInput(
                f"Player {number}",
                rating,
                f"7300000{number}",
                False,
            ),
        )
        for number, rating in enumerate((2100, 1900, 1700, 1500), start=1)
    ]


def finish_event(service: TournamentService, *, rounds: int = 2):
    tournament = service.create_tournament("Completion Test", rounds)
    players = register_players(service, tournament.id)
    service.generate_first_round(tournament.id)
    first_pairings = list(service.pairings(tournament.id, 1))
    service.save_results(
        tournament.id,
        {
            pairing.id: "white_win" if index % 2 == 0 else "draw"
            for index, pairing in enumerate(first_pairings)
        },
    )
    for round_number in range(2, rounds + 1):
        preview = service.propose_later_round(tournament.id, round_number)
        service.generate_later_round(
            tournament.id,
            round_number,
            confirmed=True,
            expected_plan=preview,
        )
        service.save_results(
            tournament.id,
            {
                pairing.id: "draw"
                for pairing in service.pairings(tournament.id, round_number)
            },
        )
    return tournament, players


def complete(service: TournamentService, tournament_id: int):
    assert service.tournament_completion_issues(tournament_id) == ()
    return service.complete_tournament(tournament_id, confirmed=True)


def test_cannot_complete_with_pending_results(service):
    tournament = service.create_tournament("Pending Final", 1)
    register_players(service, tournament.id)
    service.generate_first_round(tournament.id)

    issues = service.tournament_completion_issues(tournament.id)
    assert any("pending" in issue.lower() for issue in issues)
    with pytest.raises(TournamentError, match="pending"):
        service.complete_tournament(tournament.id, confirmed=True)

    assert service.get_tournament(tournament.id).status == "in_progress"


def test_cannot_complete_before_final_scheduled_round(service):
    tournament = service.create_tournament("Too Soon", 2)
    register_players(service, tournament.id)
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )

    issues = service.tournament_completion_issues(tournament.id)
    assert any("Final round not reached" in issue for issue in issues)
    assert any("Round 2 has not been generated" in issue for issue in issues)
    with pytest.raises(TournamentError, match="Final round not reached"):
        service.complete_tournament(tournament.id, confirmed=True)


def test_completion_preserves_records_and_freezes_mutations(service):
    tournament, players = finish_event(service)
    pairings_before = list(service.pairings(tournament.id))
    rounds_before = list(service.rounds(tournament.id))
    standings_before = list(service.standings(tournament.id))
    histories_before = service.color_histories(tournament.id)

    completed = complete(service, tournament.id)

    assert completed.status == "completed"
    assert completed.completed_at is not None
    assert service.pairings(tournament.id) == pairings_before
    assert service.rounds(tournament.id) == rounds_before
    assert service.standings(tournament.id) == standings_before
    assert service.color_histories(tournament.id) == histories_before
    assert service.audit_log(tournament.id)[0].action == "tournament_completed"

    with pytest.raises(TournamentError, match="read-only"):
        service.save_results(
            tournament.id, {pairings_before[0].id: "black_win"}
        )
    with pytest.raises(TournamentError, match="read-only"):
        service.propose_later_round(tournament.id, 2)
    with pytest.raises(TournamentError, match="read-only"):
        service.update_players(
            tournament.id,
            [
                PlayerUpdate(
                    id=players[0].id,
                    name="Changed",
                    rating=players[0].rating,
                    us_chess_id=players[0].us_chess_id,
                    is_unrated=False,
                    active=True,
                )
            ],
        )


def test_completion_preserves_requested_and_pairing_allocated_byes(service):
    tournament = service.create_tournament("Bye Final", 1)
    players = register_players(service, tournament.id)
    service.save_manual_bye(tournament.id, players[0].id, 1, 0.5)
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )
    byes_before = list(service.byes(tournament.id))
    assert sorted((bye.kind, bye.points) for bye in byes_before) == [
        ("automatic_full", 1.0),
        ("manual", 0.5),
    ]

    complete(service, tournament.id)

    assert service.byes(tournament.id) == byes_before
    standings = {standing.player_id: standing for standing in service.standings(tournament.id)}
    assert standings[players[0].id].points == 0.5
    assert standings[players[0].id].games_played == 0
    automatic_bye = next(bye for bye in byes_before if bye.kind == "automatic_full")
    assert standings[automatic_bye.player_id].points == 1.0
    assert standings[automatic_bye.player_id].games_played == 0


def test_reopen_preserves_results_allows_correction_and_can_recomplete(service):
    tournament, _ = finish_event(service, rounds=1)
    pairing = service.pairings(tournament.id, 1)[0]
    original_result = pairing.result
    complete(service, tournament.id)

    with pytest.raises(ValidationError, match="Confirm"):
        service.reopen_tournament(
            tournament.id, confirmed=False, reason="Signed slip correction"
        )
    reopened = service.reopen_tournament(
        tournament.id, confirmed=True, reason="Signed slip correction"
    )

    assert reopened.status == "in_progress"
    assert reopened.completed_at is None
    assert reopened.final_standings_needs_review is True
    assert service.pairings(tournament.id, 1)[0].result == original_result
    assert service.audit_log(tournament.id)[0].action == "tournament_reopened"

    service.reopen_round(
        tournament.id, 1, reason="Correct the signed result slip"
    )
    corrected = "black_win" if original_result != "black_win" else "white_win"
    service.save_results(
        tournament.id,
        {pairing.id: corrected},
        reason="Signed slip showed the opposite winner",
    )
    if service.rounds(tournament.id)[0].status == "reopened":
        service.complete_reopened_round(
            tournament.id, 1, reason="Correction reviewed"
        )

    assert service.pairings(tournament.id, 1)[0].result == corrected
    recompleted = complete(service, tournament.id)
    assert recompleted.status == "completed"
    assert recompleted.final_standings_needs_review is False


def test_completed_status_persists_across_repository_reload(service):
    tournament, _ = finish_event(service, rounds=1)
    complete(service, tournament.id)
    database_path = service.repository.database_path

    reloaded = TournamentService(Repository(database_path))

    restored = reloaded.get_tournament(tournament.id)
    assert restored.status == "completed"
    assert restored.completed_at is not None
    assert reloaded.tournament_completion_issues(tournament.id) == ()


def test_schema_v3_migration_adds_lifecycle_without_losing_event_data(tmp_path):
    database_path = tmp_path / "schema-v3.db"
    original = TournamentService(Repository(database_path))
    tournament = original.create_tournament("Migrated Lifecycle", 2)
    players = register_players(original, tournament.id)
    original.generate_first_round(tournament.id)
    pairing_ids = [pairing.id for pairing in original.pairings(tournament.id, 1)]

    with sqlite3.connect(database_path) as connection:
        connection.execute("ALTER TABLE tournaments DROP COLUMN status")
        connection.execute("ALTER TABLE tournaments DROP COLUMN completed_at")
        connection.execute(
            "ALTER TABLE tournaments DROP COLUMN final_standings_needs_review"
        )
        connection.execute("PRAGMA user_version = 3")

    migrated = TournamentService(Repository(database_path))
    restored = migrated.get_tournament(tournament.id)

    assert restored.status == "in_progress"
    assert restored.completed_at is None
    assert restored.final_standings_needs_review is False
    assert [player.id for player in migrated.players(tournament.id)] == [
        player.id for player in players
    ]
    assert [pairing.id for pairing in migrated.pairings(tournament.id, 1)] == pairing_ids
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION


def test_restart_keeps_player_identities_and_creates_recoverable_backup(service):
    tournament, players = finish_event(service, rounds=1)
    complete(service, tournament.id)
    expected_players = [
        (player.id, player.name, player.rating, player.us_chess_id)
        for player in service.players(tournament.id, active_only=False)
    ]

    summary = service.reset_tournament(
        tournament.id,
        mode="restart",
        confirmation_name=tournament.name,
        confirmed=True,
    )

    backup_path = Path(summary.backup_path)
    assert backup_path.exists()
    with sqlite3.connect(backup_path) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        status, pairing_count = connection.execute(
            """
            SELECT t.status, COUNT(p.id)
            FROM tournaments t
            LEFT JOIN pairings p ON p.tournament_id = t.id
            WHERE t.id = ?
            GROUP BY t.id
            """,
            (tournament.id,),
        ).fetchone()
    assert status == "completed"
    assert pairing_count > 0

    restarted = service.get_tournament(tournament.id)
    assert restarted.status == "setup"
    assert restarted.current_round == 0
    assert service.pairings(tournament.id) == []
    assert service.rounds(tournament.id) == []
    assert [
        (player.id, player.name, player.rating, player.us_chess_id)
        for player in service.players(tournament.id, active_only=False)
    ] == expected_players


def test_full_reset_clears_event_data_after_creating_backup(service):
    tournament, _ = finish_event(service, rounds=1)
    complete(service, tournament.id)

    summary = service.reset_tournament(
        tournament.id,
        mode="full_reset",
        confirmation_name=tournament.name,
        confirmed=True,
    )

    assert Path(summary.backup_path).exists()
    reset = service.get_tournament(tournament.id)
    assert reset.status == "setup"
    assert reset.current_round == 0
    assert service.players(tournament.id, active_only=False) == []
    assert service.pairings(tournament.id) == []
    assert service.byes(tournament.id) == []
    assert service.rounds(tournament.id) == []


def test_failed_reset_rolls_back_active_database_and_keeps_backup(
    service, monkeypatch
):
    tournament, _ = finish_event(service, rounds=1)
    complete(service, tournament.id)
    pairings_before = list(service.pairings(tournament.id))

    def fail_audit(*args, **kwargs):
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(service.repository, "_insert_audit", fail_audit)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        service.reset_tournament(
            tournament.id,
            mode="restart",
            confirmation_name=tournament.name,
            confirmed=True,
        )

    assert service.get_tournament(tournament.id).status == "completed"
    assert service.pairings(tournament.id) == pairings_before
    backups = list(
        (service.repository.database_path.parent / "backups").glob("*.db")
    )
    assert backups
    with sqlite3.connect(backups[-1]) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
