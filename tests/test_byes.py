from __future__ import annotations

import random

import pytest

from tournament.models import PlayerInput
from tournament.service import TournamentError, TournamentService


def register_rated_players(
    service: TournamentService, tournament_id: int, ratings: list[int]
) -> list[int]:
    return [
        service.register_player(
            tournament_id,
            PlayerInput(
                name=f"Player {index}",
                rating=rating,
                us_chess_id=None,
                is_unrated=False,
            ),
        ).id
        for index, rating in enumerate(ratings, start=1)
    ]


def test_manual_half_point_bye_is_excluded_from_pairing_and_scored(service):
    tournament = service.create_tournament("Test Swiss", 4)
    player_ids = register_rated_players(
        service, tournament.id, [2200, 2100, 2000, 1900, 1800]
    )
    bye_player_id = player_ids[-1]
    service.save_manual_bye(tournament.id, bye_player_id, 1, 0.5)

    plan = service.generate_first_round(tournament.id, rng=random.Random(1))
    standings = service.standings(tournament.id)

    assert plan.automatic_bye_player_id is None
    assert len(plan.games) == 2
    assert bye_player_id not in {
        player_id
        for game in plan.games
        for player_id in (game.white_player_id, game.black_player_id)
    }
    assert next(row for row in standings if row.player_id == bye_player_id).points == 0.5


def test_automatic_full_point_bye_updates_standings(service):
    tournament = service.create_tournament("Odd Swiss", 3)
    player_ids = register_rated_players(service, tournament.id, [2000, 1800, 1600])

    plan = service.generate_first_round(tournament.id)
    standings = service.standings(tournament.id)

    assert plan.automatic_bye_player_id == player_ids[-1]
    bye_standing = next(
        row for row in standings if row.player_id == plan.automatic_bye_player_id
    )
    assert bye_standing.points == 1.0
    assert bye_standing.games_played == 0
    assert bye_standing.bye_points == 1.0


def test_zero_point_bye_scores_zero_and_is_still_recorded(service):
    tournament = service.create_tournament("Zero Bye", 3)
    player_ids = register_rated_players(service, tournament.id, [1900, 1800, 1700])
    service.save_manual_bye(tournament.id, player_ids[2], 1, 0.0)

    service.generate_first_round(tournament.id)

    byes = service.repository.list_byes(tournament.id, 1)
    standing = next(
        row for row in service.standings(tournament.id) if row.player_id == player_ids[2]
    )
    assert [(bye.player_id, bye.points, bye.kind) for bye in byes] == [
        (player_ids[2], 0.0, "manual")
    ]
    assert standing.points == 0.0
    assert standing.games_played == 0


def test_generated_round_locks_its_byes(service):
    tournament = service.create_tournament("Locked", 3)
    player_ids = register_rated_players(service, tournament.id, [1800, 1700])
    service.generate_first_round(tournament.id)

    with pytest.raises(TournamentError, match="already generated"):
        service.save_manual_bye(tournament.id, player_ids[0], 1, 0.5)


def test_future_bye_is_persisted_but_not_in_current_standings(service):
    tournament = service.create_tournament("Future Bye", 3)
    player_ids = register_rated_players(service, tournament.id, [1800, 1700])
    service.save_manual_bye(tournament.id, player_ids[0], 2, 0.5)
    service.generate_first_round(tournament.id)

    standing = next(
        row for row in service.standings(tournament.id) if row.player_id == player_ids[0]
    )

    assert standing.points == 0.0
    assert service.repository.list_byes(tournament.id, 2)[0].points == 0.5


def test_only_future_half_point_bye_affects_full_point_bye_eligibility(service):
    half_event = service.create_tournament("Half Future", 3)
    half_players = register_rated_players(
        service, half_event.id, [2000, 1800, 1600]
    )
    service.save_manual_bye(half_event.id, half_players[-1], 2, 0.5)
    half_plan = service.generate_first_round(half_event.id)
    assert half_plan.automatic_bye_player_id == half_players[-2]

    zero_event = service.create_tournament("Zero Future", 3)
    zero_players = register_rated_players(
        service, zero_event.id, [2000, 1800, 1600]
    )
    service.save_manual_bye(zero_event.id, zero_players[-1], 2, 0.0)
    zero_plan = service.generate_first_round(zero_event.id)
    assert zero_plan.automatic_bye_player_id == zero_players[-1]

