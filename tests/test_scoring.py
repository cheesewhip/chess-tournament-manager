from __future__ import annotations

from tournament.models import ByeRecord, PairingRecord, Player
from tournament.scoring import calculate_standings, game_points


def make_player(player_id: int, name: str, rating: int) -> Player:
    return Player(
        id=player_id,
        tournament_id=1,
        name=name,
        rating=rating,
        us_chess_id=None,
        is_unrated=False,
        registration_order=player_id,
    )


def test_game_result_point_mapping():
    assert game_points("white_win") == (1.0, 0.0)
    assert game_points("draw") == (0.5, 0.5)
    assert game_points("black_win") == (0.0, 1.0)
    assert game_points("pending") is None


def test_standings_combine_results_and_byes_without_counting_byes_as_games():
    players = [
        make_player(1, "Alpha", 2000),
        make_player(2, "Bravo", 1900),
        make_player(3, "Charlie", 1800),
    ]
    pairings = [
        PairingRecord(1, 1, 1, 1, 1, 2, "draw"),
    ]
    byes = [
        ByeRecord(1, 1, 3, 1, 1.0, "automatic_full"),
        ByeRecord(2, 1, 1, 2, 0.5, "manual"),
    ]

    standings = calculate_standings(
        players, pairings, byes, through_round=1
    )

    assert [row.player_id for row in standings] == [3, 1, 2]
    assert standings[0].points == 1.0
    assert standings[0].games_played == 0
    assert standings[0].bye_points == 1.0
    assert standings[1].points == 0.5
    assert standings[1].draws == 1


def test_future_bye_is_not_scored_before_its_round():
    players = [make_player(1, "Alpha", 2000)]
    byes = [ByeRecord(1, 1, 1, 2, 0.5, "manual")]

    standings = calculate_standings(players, [], byes, through_round=1)

    assert standings[0].points == 0.0
    assert standings[0].bye_points == 0.0

