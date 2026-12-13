from __future__ import annotations

from collections import Counter

import pytest

from tournament.database import Repository
from tournament.models import PlayerInput, PlayerUpdate
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


SAMPLE_PLAYERS = [
    ("Alex Morgan", 2200, "20000001"),
    ("Blake Chen", 2050, "20000002"),
    ("Casey Rivera", 1900, "20000003"),
    ("Drew Patel", 1750, "20000004"),
    ("Emery Jones", 1600, "20000005"),
    ("Finley Kim", 1450, "20000006"),
    ("Gray Taylor", 1325, "20000007"),
    ("Harper Singh", 1200, "20000008"),
]


def create_sample_tournament(
    service: TournamentService, *, name: str = "Eight Player Swiss"
):
    tournament = service.create_tournament(name, 4, "white")
    players = [
        service.register_player(
            tournament.id,
            PlayerInput(player_name, rating, us_chess_id, False),
        )
        for player_name, rating, us_chess_id in SAMPLE_PLAYERS
    ]
    return tournament, players


def test_eight_player_pairing_results_standings_and_reload(tmp_path):
    database_path = tmp_path / "workflow.db"
    service = TournamentService(Repository(database_path))
    tournament, players = create_sample_tournament(service)
    player_ids = [player.id for player in players]

    plan = service.generate_first_round(tournament.id)

    assert plan.ranked_player_ids == tuple(player_ids)
    assert plan.automatic_bye_player_id is None
    paired_ids = [
        player_id
        for game in plan.games
        for player_id in (game.white_player_id, game.black_player_id)
    ]
    assert Counter(paired_ids) == Counter({player_id: 1 for player_id in player_ids})
    assert [
        {game.white_player_id, game.black_player_id} for game in plan.games
    ] == [
        {player_ids[0], player_ids[4]},
        {player_ids[1], player_ids[5]},
        {player_ids[2], player_ids[6]},
        {player_ids[3], player_ids[7]},
    ]

    pairings = service.repository.list_pairings(tournament.id, 1)
    result_codes = ["white_win", "black_win", "draw", "white_win"]
    service.save_results(
        tournament.id,
        {
            pairing.id: result
            for pairing, result in zip(pairings, result_codes, strict=True)
        },
    )
    service.require_round_results_complete(tournament.id, 1)

    expected_scores = {player_id: 0.0 for player_id in player_ids}
    for pairing, result in zip(pairings, result_codes, strict=True):
        if result == "white_win":
            expected_scores[pairing.white_player_id] += 1.0
        elif result == "black_win":
            expected_scores[pairing.black_player_id] += 1.0
        else:
            expected_scores[pairing.white_player_id] += 0.5
            expected_scores[pairing.black_player_id] += 0.5

    assert {
        standing.player_id: standing.points
        for standing in service.standings(tournament.id)
    } == expected_scores

    reloaded = TournamentService(Repository(database_path))
    reloaded_tournament = reloaded.get_tournament(tournament.id)
    assert reloaded_tournament.name == "Eight Player Swiss"
    assert reloaded_tournament.current_round == 1
    assert [player.rating for player in reloaded.players(tournament.id)] == [
        rating for _, rating, _ in SAMPLE_PLAYERS
    ]
    assert [
        pairing.result
        for pairing in reloaded.repository.list_pairings(tournament.id, 1)
    ] == result_codes
    assert {
        standing.player_id: standing.points
        for standing in reloaded.standings(tournament.id)
    } == expected_scores


def test_requested_and_automatic_byes_are_persisted_and_scored(tmp_path):
    database_path = tmp_path / "byes.db"
    service = TournamentService(Repository(database_path))
    tournament, players = create_sample_tournament(service, name="Bye Test")
    requested_bye_player = players[2]
    service.save_manual_bye(
        tournament.id, requested_bye_player.id, 1, 0.5
    )

    plan = service.generate_first_round(tournament.id)

    assert plan.automatic_bye_player_id == players[-1].id
    byes = service.repository.list_byes(tournament.id, 1)
    assert {
        (bye.player_id, bye.points, bye.kind) for bye in byes
    } == {
        (requested_bye_player.id, 0.5, "manual"),
        (players[-1].id, 1.0, "automatic_full"),
    }
    participants = [
        player_id
        for game in plan.games
        for player_id in (game.white_player_id, game.black_player_id)
    ] + [bye.player_id for bye in byes]
    assert Counter(participants) == Counter(
        {player.id: 1 for player in players}
    )
    scores = {
        standing.player_id: standing.points
        for standing in service.standings(tournament.id)
    }
    assert scores[requested_bye_player.id] == 0.5
    assert scores[players[-1].id] == 1.0

    reloaded = TournamentService(Repository(database_path))
    assert [
        (bye.player_id, bye.points, bye.kind)
        for bye in reloaded.repository.list_byes(tournament.id, 1)
    ] == [
        (requested_bye_player.id, 0.5, "manual"),
        (players[-1].id, 1.0, "automatic_full"),
    ]


def test_players_can_be_edited_removed_and_reactivated_before_pairing(service):
    tournament, players = create_sample_tournament(service)
    removed = players[-1]

    service.remove_player(tournament.id, removed.id)
    assert removed.id not in {
        player.id for player in service.players(tournament.id)
    }

    service.update_players(
        tournament.id,
        [
            PlayerUpdate(
                id=removed.id,
                name="Harper Singh Updated",
                rating=1250,
                us_chess_id=removed.us_chess_id,
                is_unrated=False,
                active=True,
            )
        ],
    )
    reactivated = next(
        player
        for player in service.players(tournament.id)
        if player.id == removed.id
    )
    assert reactivated.name == "Harper Singh Updated"
    assert reactivated.rating == 1250


def test_player_can_be_removed_after_pairing_without_deleting_history(service):
    tournament, players = create_sample_tournament(service)
    removed = players[0]
    service.save_manual_bye(tournament.id, removed.id, 2, 0.5)
    service.generate_first_round(tournament.id)
    original_pairings = service.repository.list_pairings(tournament.id, 1)

    service.remove_player(tournament.id, removed.id)

    assert removed.id not in {player.id for player in service.players(tournament.id)}
    assert next(
        player
        for player in service.players(tournament.id, active_only=False)
        if player.id == removed.id
    ).active is False
    assert service.repository.list_pairings(tournament.id, 1) == original_pairings
    assert service.repository.list_byes(tournament.id, 2) == []
    withdrawn_standing = next(
        row for row in service.standings(tournament.id) if row.player_id == removed.id
    )
    assert withdrawn_standing.active is False
    assert any(
        item.action == "player_removed"
        for item in service.repository.list_audit_log(tournament.id)
    )


def test_duplicate_registrations_and_invalid_ratings_are_rejected(service):
    tournament = service.create_tournament("Validation", 4)
    service.register_player(
        tournament.id, PlayerInput("Alex Morgan", 1800, "30000001", False)
    )

    with pytest.raises(ValidationError, match="already registered"):
        service.register_player(
            tournament.id,
            PlayerInput("Different Name", 1700, "30000001", False),
        )
    with pytest.raises(ValidationError, match="appears to already be registered"):
        service.register_player(
            tournament.id, PlayerInput("alex morgan", 1800, None, False)
        )
    with pytest.raises(ValidationError, match="between 0 and 4000"):
        service.register_player(
            tournament.id, PlayerInput("Too Low", -1, None, False)
        )
    with pytest.raises(ValidationError, match="between 0 and 4000"):
        service.register_player(
            tournament.id, PlayerInput("Too High", 4001, None, False)
        )
    assert len(service.players(tournament.id)) == 1


def test_pending_results_block_completion_and_invalid_results_are_rejected(service):
    tournament, _ = create_sample_tournament(service)
    service.generate_first_round(tournament.id)
    pairings = service.repository.list_pairings(tournament.id, 1)

    with pytest.raises(TournamentError, match="4 pending results"):
        service.require_round_results_complete(tournament.id, 1)
    with pytest.raises(ValidationError, match="Unknown game result"):
        service.save_results(tournament.id, {pairings[0].id: "1-0"})
    with pytest.raises(TournamentError, match="already been generated"):
        service.generate_first_round(tournament.id)

    service.save_results(
        tournament.id, {pairing.id: "draw" for pairing in pairings}
    )
    service.require_round_results_complete(tournament.id, 1)

