from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone

import pytest

from tournament.database import LATEST_SCHEMA_VERSION, SCHEMA, Repository
from tournament.models import PairingGame, Player, PlayerInput
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


RATINGS = (2200, 2050, 1900, 1750, 1600, 1450, 1325, 1200)


def event(service: TournamentService):
    tournament = service.create_tournament("Correction Test", 4)
    players = [
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"9000000{index}", False),
        )
        for index, rating in enumerate(RATINGS, start=1)
    ]
    return tournament, players


def games(players: Sequence[Player], shift: int = 0) -> list[PairingGame]:
    size = len(players)
    rotated = list(players[shift:]) + list(players[:shift])
    return [
        PairingGame(
            board_number=index + 1,
            white_player_id=rotated[index].id,
            black_player_id=rotated[index + size // 2].id,
            top_seed_player_id=rotated[index].id,
        )
        for index in range(size // 2)
    ]


def finish_round(
    service: TournamentService,
    tournament_id: int,
    round_number: int,
    result: str = "white_win",
) -> None:
    pairings = service.repository.list_pairings(tournament_id, round_number)
    service.save_results(
        tournament_id, {pairing.id: result for pairing in pairings}
    )


def completed_three_round_event(service: TournamentService):
    tournament, players = event(service)
    service.generate_first_round(tournament.id)
    finish_round(service, tournament.id, 1)
    service.repository.save_round_pairings(tournament.id, 2, games(players, 1))
    finish_round(service, tournament.id, 2)
    service.repository.save_round_pairings(tournament.id, 3, games(players, 2))
    return tournament, players


def test_half_point_bye_in_round_two_is_scored_and_not_a_game(service):
    tournament, players = event(service)
    bye_player = players[2]
    service.save_manual_bye(tournament.id, bye_player.id, 2, 0.5)
    service.generate_first_round(tournament.id)
    finish_round(service, tournament.id, 1, "draw")
    available = [player for player in players if player.id != bye_player.id][:-1]
    service.repository.save_round_pairings(tournament.id, 2, games(available))
    finish_round(service, tournament.id, 2, "draw")

    standing = next(
        row for row in service.standings(tournament.id) if row.player_id == bye_player.id
    )
    history = {
        (entry.player_id, entry.round_number): entry.code
        for entry in service.round_result_entries(tournament.id)
    }
    assert standing.points == 1.0
    assert standing.games_played == 1
    assert standing.bye_points == 0.5
    assert history[(bye_player.id, 2)] == "H"
    assert not service.repository.player_has_pairing(
        tournament.id, bye_player.id, 2
    )


def test_forfeit_is_scored_but_not_counted_as_a_played_game(service):
    tournament, _ = event(service)
    service.generate_first_round(tournament.id)
    pairing = service.repository.list_pairings(tournament.id, 1)[0]
    service.save_results(
        tournament.id,
        {
            game.id: (
                "white_forfeit_win" if game.id == pairing.id else "draw"
            )
            for game in service.repository.list_pairings(tournament.id, 1)
        },
    )

    standings = {row.player_id: row for row in service.standings(tournament.id)}
    history = {
        entry.player_id: entry.code
        for entry in service.round_result_entries(tournament.id)
        if entry.round_number == 1
    }
    assert standings[pairing.white_player_id].points == 1.0
    assert standings[pairing.white_player_id].games_played == 0
    assert standings[pairing.black_player_id].games_played == 0
    assert history[pairing.white_player_id].startswith("X ")
    assert history[pairing.black_player_id].startswith("F ")


def test_half_point_bye_policy_enforces_limits_and_allowed_rounds(service):
    tournament, players = event(service)
    player = players[0]
    service.save_manual_bye(tournament.id, player.id, 2, 0.5)

    with pytest.raises(TournamentError, match="at most 1"):
        service.save_manual_bye(tournament.id, player.id, 3, 0.5)

    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=2,
        half_point_bye_rounds=[1, 2],
        bye_request_deadline=None,
        irrevocable_bye_rounds=[],
    )
    with pytest.raises(TournamentError, match="does not permit"):
        service.save_manual_bye(tournament.id, player.id, 3, 0.5)

    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=2,
        half_point_bye_rounds=[1, 2, 3],
        bye_request_deadline=None,
        irrevocable_bye_rounds=[3],
    )
    second = service.save_manual_bye(tournament.id, player.id, 3, 0.5)
    assert second.irrevocable is True
    with pytest.raises(TournamentError, match="irrevocable"):
        service.delete_manual_bye(tournament.id, second.id)


def test_bye_request_deadline_is_enforced(service):
    tournament, players = event(service)
    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=1,
        half_point_bye_rounds=[1, 2],
        bye_request_deadline="2026-10-31T12:00:00+00:00",
        irrevocable_bye_rounds=[],
    )

    with pytest.raises(TournamentError, match="deadline has passed"):
        service.save_manual_bye(
            tournament.id,
            players[0].id,
            2,
            0.5,
            now=datetime(2026, 10, 31, 13, 0, tzinfo=timezone.utc),
        )


def test_bye_can_be_changed_and_canceled_before_pairing(service):
    tournament, players = event(service)
    bye = service.save_manual_bye(tournament.id, players[1].id, 2, 0.5)
    changed = service.save_manual_bye(tournament.id, players[1].id, 2, 0.0)
    assert changed.id == bye.id
    assert changed.points == 0.0

    service.delete_manual_bye(tournament.id, bye.id)
    assert service.repository.list_byes(tournament.id, 2) == []
    assert [item.action for item in service.repository.list_audit_log(tournament.id)][
        :3
    ] == ["bye_canceled", "bye_updated", "bye_assigned"]


def test_round_one_result_correction_recalculates_standings_and_keeps_original(service):
    tournament, _ = event(service)
    service.generate_first_round(tournament.id)
    finish_round(service, tournament.id, 1)
    pairing = service.repository.list_pairings(tournament.id, 1)[0]
    before = {
        row.player_id: row.points for row in service.standings(tournament.id)
    }

    service.reopen_round(tournament.id, 1, reason="Result slip was reversed")
    service.save_results(
        tournament.id,
        {pairing.id: "black_win"},
        reason="Verified signed result slip",
    )

    after = {row.player_id: row.points for row in service.standings(tournament.id)}
    corrected = service.repository.list_pairings(tournament.id, 1)[0]
    assert before[pairing.white_player_id] == 1.0
    assert after[pairing.white_player_id] == 0.0
    assert after[pairing.black_player_id] == 1.0
    assert corrected.result == "black_win"
    assert corrected.original_result == "white_win"
    assert service.repository.get_round(tournament.id, 1).status == "completed"
    assert any(
        entry.action == "result_corrected"
        for entry in service.repository.list_audit_log(tournament.id, round_number=1)
    )


def test_most_recent_result_correction_can_be_undone(service):
    tournament, _ = event(service)
    service.generate_first_round(tournament.id)
    finish_round(service, tournament.id, 1)
    pairing = service.repository.list_pairings(tournament.id, 1)[0]
    service.reopen_round(tournament.id, 1, reason="Review result")
    service.save_results(
        tournament.id,
        {pairing.id: "black_win"},
        reason="First correction",
    )
    correction = next(
        event
        for event in service.repository.list_audit_log(tournament.id)
        if event.action == "result_corrected"
    )

    service.undo_result_correction(
        tournament.id, correction.id, reason="Correction was entered on wrong board"
    )

    restored = service.repository.list_pairings(tournament.id, 1)[0]
    assert restored.result == "white_win"
    assert restored.original_result == "white_win"
    assert any(
        event.action == "result_correction_undone"
        for event in service.repository.list_audit_log(tournament.id)
    )


def test_round_two_correction_marks_unstarted_round_three_pairings_stale(service):
    tournament, _ = completed_three_round_event(service)
    pairing = service.repository.list_pairings(tournament.id, 2)[0]
    original_round_three = service.repository.list_pairings(tournament.id, 3)

    service.reopen_round(tournament.id, 2, reason="Incorrect result reported")
    impact = service.save_results(
        tournament.id,
        {pairing.id: "black_win"},
        reason="Players confirmed the correction",
    )

    round_three = service.repository.get_round(tournament.id, 3)
    assert impact.stale_rounds == (3,)
    assert round_three.pairings_stale is True
    assert service.repository.list_pairings(tournament.id, 3) == original_round_three
    with pytest.raises(TournamentError, match="outdated"):
        service.start_round(tournament.id, 3)

    with pytest.raises(ValidationError, match="Confirm replacement"):
        service.replace_round_pairings(
            tournament.id,
            3,
            games(list(service.players(tournament.id)), 3),
            confirmed=False,
            reason="Standings changed",
        )


def test_correction_preserves_a_later_completed_round(service):
    tournament, _ = completed_three_round_event(service)
    finish_round(service, tournament.id, 3, "draw")
    round_three_before = service.repository.list_pairings(tournament.id, 3)
    pairing = service.repository.list_pairings(tournament.id, 2)[0]

    service.reopen_round(tournament.id, 2, reason="Late result verification")
    impact = service.save_results(
        tournament.id,
        {pairing.id: "black_win"},
        reason="Corrected after round 3 was completed",
    )

    assert impact.protected_rounds == (3,)
    assert impact.stale_rounds == ()
    assert service.repository.get_round(tournament.id, 3).status == "completed"
    assert service.repository.list_pairings(tournament.id, 3) == round_three_before


def test_duplicate_game_and_bye_assignments_are_rejected(service):
    tournament, players = event(service)
    service.save_manual_bye(tournament.id, players[0].id, 2, 0.5)
    conflicting_game = PairingGame(1, players[0].id, players[1].id, players[0].id)

    with pytest.raises(sqlite3.IntegrityError, match="already has a bye"):
        service.repository.save_round_pairings(
            tournament.id, 2, [conflicting_game]
        )
    assert service.repository.get_round(tournament.id, 2) is None

    duplicate_player_games = [
        PairingGame(1, players[0].id, players[1].id, players[0].id),
        PairingGame(2, players[2].id, players[0].id, players[2].id),
    ]
    service.delete_manual_bye(
        tournament.id, service.repository.list_byes(tournament.id, 2)[0].id
    )
    with pytest.raises(sqlite3.IntegrityError, match="already has a game"):
        service.repository.save_round_pairings(
            tournament.id, 2, duplicate_player_games
        )
    assert service.repository.get_round(tournament.id, 2) is None


def test_policy_corrections_and_audit_log_persist_after_reload(tmp_path):
    database_path = tmp_path / "persistent-corrections.db"
    service = TournamentService(Repository(database_path))
    tournament, _ = event(service)
    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=2,
        half_point_bye_rounds=[1, 2, 3],
        bye_request_deadline="2030-01-01T12:00:00+00:00",
        irrevocable_bye_rounds=[3],
    )
    service.generate_first_round(tournament.id)
    finish_round(service, tournament.id, 1)
    pairing = service.repository.list_pairings(tournament.id, 1)[0]
    service.reopen_round(tournament.id, 1, reason="Persist reopen")
    service.save_results(
        tournament.id,
        {pairing.id: "black_win"},
        reason="Persist correction",
    )

    reloaded = TournamentService(Repository(database_path))
    restored = reloaded.get_tournament(tournament.id)
    restored_pairing = reloaded.repository.list_pairings(tournament.id, 1)[0]
    assert restored.half_point_bye_limit == 2
    assert restored.half_point_bye_rounds == (1, 2, 3)
    assert restored.irrevocable_bye_rounds == (3,)
    assert restored_pairing.result == "black_win"
    assert restored_pairing.original_result == "white_win"
    assert reloaded.repository.get_round(tournament.id, 1).status == "completed"
    assert any(
        event.action == "result_corrected"
        for event in reloaded.repository.list_audit_log(tournament.id)
    )


def test_schema_migration_preserves_legacy_tournament_data(tmp_path):
    database_path = tmp_path / "legacy.db"
    with sqlite3.connect(database_path) as connection:
        connection.executescript(SCHEMA)
        tournament_id = connection.execute(
            """
            INSERT INTO tournaments (name, number_of_rounds, first_board_top_color)
            VALUES ('Legacy Event', 3, 'white')
            """
        ).lastrowid
        player_id = connection.execute(
            """
            INSERT INTO players (
                tournament_id, name, rating, us_chess_id, is_unrated,
                registration_order
            ) VALUES (?, 'Legacy Player', 1800, '77777777', 0, 1)
            """,
            (tournament_id,),
        ).lastrowid
        connection.execute(
            """
            INSERT INTO byes (tournament_id, player_id, round_number, points, kind)
            VALUES (?, ?, 1, 0.5, 'manual')
            """,
            (tournament_id, player_id),
        )

    repository = Repository(database_path)

    assert repository.get_tournament(tournament_id).name == "Legacy Event"
    assert repository.list_players(tournament_id)[0].name == "Legacy Player"
    assert repository.list_byes(tournament_id)[0].points == 0.5
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == LATEST_SCHEMA_VERSION

