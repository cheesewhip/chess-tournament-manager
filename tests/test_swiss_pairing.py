from __future__ import annotations

import pytest

from tournament.swiss import (
    SwissPairingError,
    SwissPairingRequest,
    SwissPairingSettings,
    SwissPlayerState,
    due_color,
    generate_swiss_pairings,
)


def player(
    player_id: int,
    rating: int,
    *,
    score: float = 1.0,
    opponents: frozenset[int] = frozenset(),
    unplayed_opponents: frozenset[int] = frozenset(),
    colors: tuple[str | None, ...] = (),
    active: bool = True,
    eligible: bool = True,
    full_byes: int = 0,
    forfeit_wins: int = 0,
    committed_half_bye: bool = False,
) -> SwissPlayerState:
    return SwissPlayerState(
        player_id=player_id,
        pairing_number=player_id,
        rating=rating,
        score=score,
        active=active,
        eligible_this_round=eligible,
        played_opponents=opponents,
        unplayed_opponents=unplayed_opponents,
        color_history=colors,
        full_point_byes=full_byes,
        unplayed_forfeit_wins=forfeit_wins,
        committed_half_point_bye=committed_half_bye,
    )


def request(*players: SwissPlayerState, settings: SwissPairingSettings | None = None):
    return SwissPairingRequest(
        tournament_id=1,
        round_number=3,
        total_rounds=5,
        players=tuple(players),
        settings=settings or SwissPairingSettings(),
    )


def opponent_pairs(plan) -> set[frozenset[int]]:
    return {
        frozenset((game.white_player_id, game.black_player_id))
        for game in plan.games
    }


def colors_by_player(plan) -> dict[int, str]:
    colors: dict[int, str] = {}
    for game in plan.games:
        colors[game.white_player_id] = "white"
        colors[game.black_player_id] = "black"
    return colors


def test_equal_score_group_uses_natural_upper_half_lower_half_pairings():
    players = tuple(player(index, 2100 - index * 100) for index in range(1, 9))

    plan = generate_swiss_pairings(request(*players))

    assert opponent_pairs(plan) == {
        frozenset((1, 5)),
        frozenset((2, 6)),
        frozenset((3, 7)),
        frozenset((4, 8)),
    }
    assert plan.full_point_bye_player_id is None
    assert not any(item.code == "interchange" for item in plan.diagnostics)


def test_odd_score_groups_float_bottom_player_to_top_compatible_opponent():
    players = (
        player(1, 2200, score=2.0),
        player(2, 2100, score=2.0),
        player(3, 2000, score=2.0),
        player(4, 1900, score=1.5),
        player(5, 1800, score=1.5),
        player(6, 1700, score=1.5),
    )

    plan = generate_swiss_pairings(request(*players))

    assert frozenset((3, 4)) in opponent_pairs(plan)
    assert sum(game.is_floater_pairing for game in plan.games) == 1
    assert any(item.code == "score_group_floater" for item in plan.diagnostics)


def test_odd_group_residual_players_are_split_upper_half_lower_half():
    players = tuple(
        player(
            index,
            2400 - index * 100,
            score=2.0 if index <= 5 else 1.5,
        )
        for index in range(1, 9)
    )

    plan = generate_swiss_pairings(request(*players))

    assert opponent_pairs(plan) == {
        frozenset((1, 3)),
        frozenset((2, 4)),
        frozenset((5, 6)),
        frozenset((7, 8)),
    }


def test_repeat_opponent_is_avoided_by_transposition():
    players = (
        player(1, 2000, opponents=frozenset({3})),
        player(2, 1900),
        player(3, 1800, opponents=frozenset({1})),
        player(4, 1700),
    )

    plan = generate_swiss_pairings(request(*players))

    assert opponent_pairs(plan) == {
        frozenset((1, 4)),
        frozenset((2, 3)),
    }
    assert any(item.code == "transposition" for item in plan.diagnostics)


def test_unplayed_forfeit_opponent_does_not_block_later_pairing():
    players = (
        player(1, 2000, unplayed_opponents=frozenset({3})),
        player(2, 1900),
        player(3, 1800, unplayed_opponents=frozenset({1})),
        player(4, 1700),
    )

    plan = generate_swiss_pairings(request(*players))

    assert frozenset((1, 3)) in opponent_pairs(plan)


def test_color_compatible_transposition_is_preferred_within_halves():
    players = (
        player(1, 2000, colors=("white",)),
        player(2, 1900, colors=("black",)),
        player(3, 1800, colors=("white",)),
        player(4, 1700, colors=("black",)),
    )

    plan = generate_swiss_pairings(request(*players))
    assigned = colors_by_player(plan)

    assert opponent_pairs(plan) == {
        frozenset((1, 4)),
        frozenset((2, 3)),
    }
    assert assigned == {1: "black", 2: "white", 3: "black", 4: "white"}


def test_equalization_has_priority_over_alternation_for_color_assignment():
    unequal = player(1, 2000, colors=("white", "white", "black"))
    equal = player(2, 1900, colors=("black", "white"))

    plan = generate_swiss_pairings(request(unequal, equal))
    assigned = colors_by_player(plan)

    assert due_color(unequal) == "black"
    assert due_color(equal) == "black"
    assert assigned[unequal.player_id] == "black"
    assert assigned[equal.player_id] == "white"


def test_color_alternation_and_unplayed_rounds_are_handled_correctly():
    first = player(1, 2000, colors=("white", None))
    second = player(2, 1900, colors=(None, "black"))

    plan = generate_swiss_pairings(request(first, second))
    assigned = colors_by_player(plan)

    assert due_color(first) == "black"
    assert due_color(second) == "white"
    assert assigned == {1: "black", 2: "white"}


def test_third_same_color_is_avoided_when_the_other_orientation_works():
    first = player(1, 2000, colors=("white", "white"))
    second = player(2, 1900, colors=("black", "white"))

    plan = generate_swiss_pairings(request(first, second))

    assert colors_by_player(plan) == {1: "black", 2: "white"}
    assert not any(item.code == "third_same_color" for item in plan.diagnostics)


def test_full_point_bye_excludes_prior_bye_and_forfeit_winners():
    players = (
        player(1, 2100),
        player(2, 2000),
        player(3, 1900, committed_half_bye=True),
        player(4, 1800, forfeit_wins=1),
        player(5, 1700, full_byes=1),
    )

    plan = generate_swiss_pairings(request(*players))

    assert plan.full_point_bye_player_id == 2
    assert not plan.requires_director_review


def test_full_point_bye_with_half_point_commitment_requires_review():
    players = (
        player(1, 2100, full_byes=1),
        player(2, 2000, committed_half_bye=True),
        player(3, 1900, forfeit_wins=1),
    )

    plan = generate_swiss_pairings(request(*players))

    assert plan.full_point_bye_player_id == 2
    assert plan.requires_director_review
    assert any(
        item.code == "bye_after_half_point_commitment"
        for item in plan.diagnostics
    )


def test_full_point_bye_does_not_leave_lowest_score_group_for_half_commitment():
    players = (
        player(1, 2100, score=2.0),
        player(2, 2000, score=2.0),
        player(3, 1900, score=0.5, committed_half_bye=True),
        player(4, 1800, score=1.0),
        player(5, 1700, score=1.0),
    )

    plan = generate_swiss_pairings(request(*players))

    assert plan.full_point_bye_player_id == 3
    assert plan.requires_director_review
    assert any(
        item.code == "bye_after_half_point_commitment"
        for item in plan.diagnostics
    )


def test_inactive_and_current_bye_players_are_excluded():
    players = (
        player(1, 2000),
        player(2, 1900),
        player(3, 1800, active=False),
        player(4, 1700, eligible=False),
    )

    plan = generate_swiss_pairings(request(*players))

    assert opponent_pairs(plan) == {frozenset((1, 2))}
    assert plan.full_point_bye_player_id is None


def test_pairing_output_is_deterministic():
    players = tuple(player(index, 2200 - index * 75) for index in range(1, 9))

    first = generate_swiss_pairings(request(*players))
    second = generate_swiss_pairings(request(*reversed(players)))

    assert first == second


def test_backtracking_revises_natural_first_choice_to_complete_matching():
    players = (
        player(1, 2000, opponents=frozenset({2})),
        player(2, 1900, opponents=frozenset({1, 4})),
        player(3, 1800),
        player(4, 1700, opponents=frozenset({2})),
    )

    plan = generate_swiss_pairings(request(*players))

    assert opponent_pairs(plan) == {
        frozenset((1, 4)),
        frozenset((2, 3)),
    }


def test_repeat_requires_explicit_exception_setting():
    players = (
        player(1, 2000, opponents=frozenset({2})),
        player(2, 1900, opponents=frozenset({1})),
    )

    with pytest.raises(SwissPairingError, match="No complete pairing"):
        generate_swiss_pairings(request(*players))

    plan = generate_swiss_pairings(
        request(
            *players,
            settings=SwissPairingSettings(allow_repeat_if_unavoidable=True),
        )
    )
    assert opponent_pairs(plan) == {frozenset((1, 2))}
    assert plan.requires_director_review
    assert any(item.code == "repeat_opponent" for item in plan.diagnostics)


def test_invalid_asymmetric_opponent_history_is_rejected():
    players = (
        player(1, 2000, opponents=frozenset({2})),
        player(2, 1900),
    )

    with pytest.raises(SwissPairingError, match="symmetric"):
        generate_swiss_pairings(request(*players))

