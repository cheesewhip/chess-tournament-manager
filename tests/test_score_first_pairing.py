from __future__ import annotations

import pytest

from tournament.swiss import (
    SwissPairingError,
    SwissPairingRequest,
    SwissPairingSettings,
    SwissPlayerState,
    generate_swiss_pairings,
)


def make_player(
    number: int,
    score: float,
    *,
    opponents: frozenset[int] = frozenset(),
    colors: tuple[str, ...] = (),
) -> SwissPlayerState:
    return SwissPlayerState(
        player_id=number,
        pairing_number=number,
        rating=2400 - number * 50,
        score=score,
        played_opponents=opponents,
        color_history=colors,
    )


def plan(*players: SwissPlayerState):
    return generate_swiss_pairings(
        SwissPairingRequest(1, 4, 5, tuple(players))
    )


def pairs(result) -> set[frozenset[int]]:
    return {
        frozenset((game.white_player_id, game.black_player_id))
        for game in result.games
    }


def test_maximum_gap_precedes_additive_gap_and_floater_count():
    # One 1.5-point drop and three 0.5-point drops both total 1.5 points.
    # A purely additive objective can tie; the round-level max objective cannot.
    result = plan(
        make_player(1, 3.0),
        make_player(2, 2.5),
        make_player(3, 2.5),
        make_player(4, 2.0),
        make_player(5, 2.0),
        make_player(6, 1.5),
    )

    assert result.maximum_score_difference == 0.5
    assert result.total_score_difference == 1.5
    assert all(game.score_difference == 0.5 for game in result.games)


def test_total_gap_breaks_ties_after_the_maximum_gap():
    result = plan(
        make_player(1, 3.0),
        make_player(2, 2.5),
        make_player(3, 2.0),
        make_player(4, 1.5),
        make_player(5, 1.0),
        make_player(6, 0.0),
    )

    assert result.maximum_score_difference == 1.0
    assert result.total_score_difference == 2.0
    assert pairs(result) == {
        frozenset((1, 2)),
        frozenset((3, 4)),
        frozenset((5, 6)),
    }


def test_repeat_restrictions_override_closer_same_group_pairings():
    result = plan(
        make_player(1, 2.0, opponents=frozenset({2})),
        make_player(2, 2.0, opponents=frozenset({1})),
        make_player(3, 1.5, opponents=frozenset({4})),
        make_player(4, 1.5, opponents=frozenset({3})),
    )

    assert result.maximum_score_difference == 0.5
    assert pairs(result) in (
        {frozenset((1, 3)), frozenset((2, 4))},
        {frozenset((1, 4)), frozenset((2, 3))},
    )


def test_color_allocation_is_applied_after_score_objectives():
    result = plan(
        make_player(1, 2.0, colors=("white",)),
        make_player(2, 2.0, colors=("black",)),
    )

    game = result.games[0]
    assert game.white_player_id == 2
    assert game.black_player_id == 1
    assert result.maximum_score_difference == 0.0


def test_odd_field_assigns_eligible_bye_then_optimizes_remaining_scores():
    result = plan(
        make_player(1, 2.0),
        make_player(2, 1.5),
        make_player(3, 1.5),
        make_player(4, 1.0),
        make_player(5, 0.5),
    )

    assert result.full_point_bye_player_id == 5
    assert result.maximum_score_difference == 0.5
    assert {player_id for pair in pairs(result) for player_id in pair} == {
        1,
        2,
        3,
        4,
    }


def test_hard_restrictions_report_conflict_instead_of_being_broken():
    players = tuple(make_player(number, 1.0) for number in range(1, 5))
    request = SwissPairingRequest(
        1,
        4,
        5,
        players,
        SwissPairingSettings(restricted_pairs=((1, 2), (1, 3), (1, 4))),
    )

    with pytest.raises(SwissPairingError, match="No complete pairing"):
        generate_swiss_pairings(request)

