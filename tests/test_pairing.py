from __future__ import annotations

import random

from tournament.models import Player
from tournament.pairing import make_first_round_pairings, rank_first_round_players


def player(player_id: int, rating: int | None, *, unrated: bool = False) -> Player:
    return Player(
        id=player_id,
        tournament_id=1,
        name=f"Player {player_id}",
        rating=rating,
        us_chess_id=None,
        is_unrated=unrated,
        registration_order=player_id,
    )


def test_first_round_pairs_top_half_to_bottom_half_and_alternates_colors():
    players = [player(index, 2500 - index * 100) for index in range(1, 7)]

    plan = make_first_round_pairings(players, first_board_top_color="white")

    assert plan.automatic_bye_player_id is None
    assert [
        (game.white_player_id, game.black_player_id, game.top_seed_player_id)
        for game in plan.games
    ] == [
        (1, 4, 1),
        (5, 2, 2),
        (3, 6, 3),
    ]


def test_first_board_can_start_with_top_player_as_black():
    players = [player(index, 2500 - index * 100) for index in range(1, 5)]

    plan = make_first_round_pairings(players, first_board_top_color="black")

    assert [(game.white_player_id, game.black_player_id) for game in plan.games] == [
        (3, 1),
        (2, 4),
    ]


def test_odd_field_gives_bye_to_lowest_rated_not_an_unrated_player():
    players = [
        player(1, 2000),
        player(2, 1800),
        player(3, 1600),
        player(4, None, unrated=True),
        player(5, None, unrated=True),
    ]

    plan = make_first_round_pairings(players, rng=random.Random(7))

    assert plan.automatic_bye_player_id == 3
    paired_ids = {
        player_id
        for game in plan.games
        for player_id in (game.white_player_id, game.black_player_id)
    }
    assert paired_ids == {1, 2, 4, 5}


def test_future_requested_bye_makes_player_ineligible_for_initial_full_bye():
    players = [
        player(1, 2000),
        player(2, 1800),
        player(3, 1600),
        player(4, None, unrated=True),
        player(5, None, unrated=True),
    ]

    plan = make_first_round_pairings(
        players, full_point_bye_ineligible_ids=frozenset({3})
    )

    assert plan.automatic_bye_player_id == 2


def test_equal_ratings_and_unrateds_are_randomized_reproducibly():
    players = [
        player(1, 1800),
        player(2, 1800),
        player(3, None, unrated=True),
        player(4, None, unrated=True),
    ]

    first = rank_first_round_players(players, random.Random(11))
    second = rank_first_round_players(players, random.Random(11))

    assert [item.id for item in first] == [item.id for item in second]
    assert all(not item.is_unrated for item in first[:2])
    assert all(item.is_unrated for item in first[2:])

