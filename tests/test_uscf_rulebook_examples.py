"""Exact regression cases independently derived from US Chess Rules 28L/29D/29E."""

from __future__ import annotations

import pytest

from tournament.swiss import (
    SwissPairingRequest,
    SwissPairingSettings,
    SwissPlayerState,
    generate_swiss_pairings,
)


def colors(history: str) -> tuple[str, ...]:
    return tuple("white" if value == "W" else "black" for value in history)


def games(plan) -> set[tuple[int, int]]:
    return {
        (game.white_player_id, game.black_player_id)
        for game in plan.games
    }


def request(*players: SwissPlayerState, round_number: int = 4, rounds: int = 5):
    return SwissPairingRequest(1, round_number, rounds, tuple(players))


def test_rule_29e5e_example_1_prefers_70_point_transposition():
    players = (
        SwissPlayerState(1, 1, 2050, 3.0, color_history=colors("WBW")),
        SwissPlayerState(2, 2, 1870, 3.0, color_history=colors("BWB")),
        SwissPlayerState(3, 3, 1850, 3.0, color_history=colors("WBW")),
        SwissPlayerState(4, 4, 1780, 3.0, color_history=colors("BWB")),
    )

    plan = generate_swiss_pairings(request(*players))

    assert games(plan) == {(4, 1), (2, 3)}
    assert {item.code for item in plan.diagnostics} == {"transposition"}
    assert all("70 points" in item.message for item in plan.diagnostics)


@pytest.mark.parametrize(
    ("bottom_rating", "expected"),
    [
        (1720, {(1, 4), (3, 2)}),  # Exactly 80: switch is permitted.
        (1719, {(1, 3), (4, 2)}),  # 81: alternation alone cannot justify it.
    ],
)
def test_rule_29e5a_80_point_boundary(bottom_rating, expected):
    players = (
        SwissPlayerState(1, 1, 2000, 2.0, color_history=colors("WB")),
        SwissPlayerState(2, 2, 1900, 2.0, color_history=colors("BW")),
        SwissPlayerState(3, 3, 1800, 2.0, color_history=colors("WB")),
        SwissPlayerState(4, 4, bottom_rating, 2.0, color_history=colors("BW")),
    )

    plan = generate_swiss_pairings(
        request(*players, round_number=3)
    )

    assert games(plan) == expected


@pytest.mark.parametrize(
    ("bottom_rating", "expected"),
    [
        (1500, {(4, 1), (2, 3)}),  # Exactly 200: equalization permits it.
        (1499, {(3, 1), (2, 4)}),  # 201: standard rating limit controls.
    ],
)
def test_rule_29e5b_200_point_boundary(bottom_rating, expected):
    players = (
        SwissPlayerState(1, 1, 2300, 3.0, color_history=colors("WBW")),
        SwissPlayerState(2, 2, 2000, 3.0, color_history=colors("BWB")),
        SwissPlayerState(3, 3, 1700, 3.0, color_history=colors("WBW")),
        SwissPlayerState(4, 4, bottom_rating, 3.0, color_history=colors("BWB")),
    )

    plan = generate_swiss_pairings(request(*players))

    assert games(plan) == expected


def test_rule_29e5c_rating_limit_exception_is_explicit_and_warned():
    players = (
        SwissPlayerState(1, 1, 2300, 3.0, color_history=colors("WBW")),
        SwissPlayerState(2, 2, 2000, 3.0, color_history=colors("BWB")),
        SwissPlayerState(3, 3, 1700, 3.0, color_history=colors("WBW")),
        SwissPlayerState(4, 4, 1499, 3.0, color_history=colors("BWB")),
    )
    pairing_request = request(*players)
    pairing_request = SwissPairingRequest(
        pairing_request.tournament_id,
        pairing_request.round_number,
        pairing_request.total_rounds,
        pairing_request.players,
        SwissPairingSettings(allow_rating_limit_exception=True),
    )

    plan = generate_swiss_pairings(pairing_request)

    assert games(plan) == {(4, 1), (2, 3)}
    assert plan.requires_director_review
    assert any(
        item.code == "rating_limit_exception"
        for item in plan.diagnostics
    )


def test_rule_29e7_example_2_look_ahead_exact_pairings_and_colors():
    data = (
        (2320, "WBWB"),
        (2278, "BWBW"),
        (2212, "BWBW"),
        (2199, "WBWB"),
        (2178, "WBWB"),
        (1980, "WBWB"),
        (1951, "WBWB"),
        (1910, "BWBW"),
        (1896, "BWBW"),
        (1800, "WBWB"),
    )
    players = tuple(
        SwissPlayerState(
            number,
            number,
            rating,
            4.0,
            color_history=colors(history),
        )
        for number, (rating, history) in enumerate(data, start=1)
    )

    plan = generate_swiss_pairings(
        request(*players, round_number=5)
    )

    assert games(plan) == {
        (1, 6),
        (7, 2),
        (10, 3),
        (4, 9),
        (5, 8),
    }


def test_rule_29d1_natural_odd_player_faces_highest_compatible_lower_group():
    players = (
        SwissPlayerState(1, 1, 2100, 2.0),
        SwissPlayerState(2, 3, 2000, 2.0),
        SwissPlayerState(3, 5, 1900, 2.0),
        SwissPlayerState(4, 2, 2050, 1.5),
        SwissPlayerState(5, 4, 1800, 1.5),
        SwissPlayerState(6, 6, 1700, 1.5),
    )

    plan = generate_swiss_pairings(
        request(*players, round_number=3)
    )

    assert games(plan) == {(1, 2), (3, 4), (5, 6)}
    floater = next(
        item for item in plan.diagnostics if item.code == "score_group_floater"
    )
    assert floater.player_ids == (3, 4)


def test_rule_29e7_example_5_odd_group_switch_exact_pairings_and_colors():
    players = (
        SwissPlayerState(1, 1, 2100, 3.0, color_history=colors("BWB")),
        SwissPlayerState(2, 4, 1990, 3.0, color_history=colors("WBW")),
        SwissPlayerState(3, 2, 2080, 3.0, color_history=colors("BWB")),
        SwissPlayerState(4, 3, 2050, 2.5, color_history=colors("WBW")),
        SwissPlayerState(5, 5, 1980, 2.5, color_history=colors("BWB")),
        SwissPlayerState(6, 6, 1800, 2.5, color_history=colors("BWB")),
    )

    plan = generate_swiss_pairings(request(*players))

    assert games(plan) == {(1, 2), (3, 4), (5, 6)}
    assert next(
        game for game in plan.games if game.is_floater_pairing
    ).white_player_id == 3


def test_rule_28l2_unrated_categories_are_ordered_within_lowest_group():
    players = (
        SwissPlayerState(1, 1, 2200, 2.0),
        SwissPlayerState(
            2,
            2,
            None,
            0.0,
            is_unrated=True,
            unrated_bye_category="new_player",
        ),
        SwissPlayerState(
            3,
            3,
            None,
            0.0,
            is_unrated=True,
            unrated_bye_category="pending_rating",
        ),
    )

    plan = generate_swiss_pairings(request(*players))

    assert plan.full_point_bye_player_id == 3
    assert any(
        item.code == "pending_rating_full_point_bye"
        for item in plan.diagnostics
    )
    assert not plan.requires_director_review


def test_rule_28l5_new_player_in_four_round_event_requires_review():
    players = (
        SwissPlayerState(1, 1, 2200, 2.0),
        SwissPlayerState(2, 2, 2100, 2.0),
        SwissPlayerState(
            3,
            3,
            None,
            0.0,
            is_unrated=True,
            unrated_bye_category="new_player",
        ),
    )

    plan = generate_swiss_pairings(
        request(*players, round_number=3, rounds=4)
    )

    assert plan.full_point_bye_player_id == 3
    assert plan.requires_director_review
    assert any(
        item.code == "new_player_full_point_bye"
        for item in plan.diagnostics
    )
