"""Regression checks for independently reviewed US Chess discrepancies.

Reference: US Chess Official Rules of Chess, 7th Edition, January 2026,
Rule 29E5e Example 2 and Rule 28L2.
"""

from tournament.swiss import (
    SwissPairingRequest,
    SwissPlayerState,
    generate_swiss_pairings,
)


def paired_id_sets(plan):
    return {
        frozenset((game.white_player_id, game.black_player_id))
        for game in plan.games
    }


def test_rule_29e5e_example_2_prefers_20_point_interchange():
    players = (
        SwissPlayerState(
            1,
            1,
            2050,
            3.0,
            color_history=("white", "black", "white"),
        ),
        SwissPlayerState(
            2,
            2,
            1870,
            3.0,
            color_history=("black", "white", "black"),
        ),
        SwissPlayerState(
            3,
            3,
            1850,
            3.0,
            color_history=("white", "black", "white"),
        ),
        SwissPlayerState(
            4,
            4,
            1750,
            3.0,
            color_history=("black", "white", "black"),
        ),
    )
    plan = generate_swiss_pairings(
        SwissPairingRequest(1, 4, 5, players)
    )
    assert paired_id_sets(plan) == {
        frozenset((1, 2)),
        frozenset((3, 4)),
    }
    assert {
        (game.white_player_id, game.black_player_id) for game in plan.games
    } == {(2, 1), (4, 3)}


def test_rule_28l2_does_not_jump_score_groups_for_rated_preference():
    players = (
        SwissPlayerState(1, 1, 2300, 2.0),
        SwissPlayerState(2, 2, 2100, 2.0),
        SwissPlayerState(3, 3, None, 0.0, is_unrated=True),
    )
    plan = generate_swiss_pairings(
        SwissPairingRequest(1, 3, 5, players)
    )
    assert plan.full_point_bye_player_id == 3
    assert plan.requires_director_review
    assert any(
        diagnostic.code == "unknown_unrated_bye_category"
        for diagnostic in plan.diagnostics
    )
