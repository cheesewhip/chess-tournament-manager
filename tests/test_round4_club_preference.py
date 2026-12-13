"""Regression test for the Score-First Swiss objective in Round 4.

Derived from a practice event's results after Round 3, using pairing numbers,
scores, ratings, and opponents only. Color histories intentionally left empty:
this test isolates score-group priority from color preferences.

Rule 29D2 may favor fewer total floaters even if one player crosses more
score groups. Score-First Swiss deliberately minimizes the maximum score gap
first, so this is not a US Chess conformance test or a demonstration of an
official rules violation.
"""

from tournament.swiss import (
    SwissPlayerState,
    SwissPairingRequest,
    generate_swiss_pairings,
)

# Pairing number: (rating, points, opponents in previous rounds)
HISTORY = {
    1: (2600, 3.0, (11, 9, 2)),
    2: (2400, 2.0, (12, 16, 1)),
    3: (2400, 2.5, (13, 15, 10)),
    4: (2400, 2.5, (14, 20, 15)),
    5: (2400, 2.0, (15, 13, 11)),
    6: (2300, 2.0, (16, 12, 14)),
    7: (2200, 2.0, (None, 14, 20)),  # Half-point bye in Round 1
    8: (2200, 2.0, (17, 19, 16)),
    9: (2200, 1.5, (18, 1, 17)),
    10: (2100, 2.0, (19, 17, 3)),
    11: (1900, 1.0, (1, 18, 5)),
    12: (1800, 0.0, (2, 6, 19)),
    13: (1700, 0.0, (3, 5, 18)),
    14: (1600, 1.0, (4, 7, 6)),
    15: (1400, 1.5, (5, 3, 4)),
    16: (1300, 1.0, (6, 2, 8)),
    17: (1200, 1.5, (8, 10, 9)),
    18: (1100, 1.0, (9, 11, 13)),
    19: (1100, 1.0, (10, 8, 12)),
    20: (1000, 1.0, (None, 4, 7)),  # Full-point bye in Round 1
}

# One repeat-free alternative using only adjacent score groups. The actual
# US Chess pairing must also account for color history, which is omitted here.
EXAMPLE_ADJACENT_GROUP_PAIRING = ((1, 3), (4, 2), (5, 7), (6, 10), (8, 9),
                          (15, 17), (11, 20), (14, 19), (16, 18), (12, 13))


def _players():
    return tuple(
        SwissPlayerState(
            player_id=no,
            pairing_number=no,
            rating=rating,
            score=score,
            played_opponents=frozenset(x for x in opponents if x is not None),
        )
        for no, (rating, score, opponents) in HISTORY.items()
    )


def test_adjacent_score_group_matching_is_available():
    """Demonstrate the large 1.5-point mismatch is not forced by opponents."""
    seen = set()
    for a, b in EXAMPLE_ADJACENT_GROUP_PAIRING:
        assert a not in seen and b not in seen
        seen.update((a, b))
        assert b not in HISTORY[a][2], (a, b)
        assert a not in HISTORY[b][2], (a, b)
        assert abs(HISTORY[a][1] - HISTORY[b][1]) <= 0.5
    assert seen == set(range(1, 21))


def test_round4_score_first_default_prefers_adjacent_score_groups():
    """The default policy minimizes the complete round's maximum score gap."""
    plan = generate_swiss_pairings(
        SwissPairingRequest(
            tournament_id=1,
            round_number=4,
            total_rounds=5,
            players=_players(),
        )
    )
    assert len(plan.games) == 10
    assert plan.full_point_bye_player_id is None
    games = [frozenset((g.white_player_id, g.black_player_id)) for g in plan.games]
    assert len(set().union(*games)) == 20
    assert all(
        b not in HISTORY[a][2] for match in games for a in match
        for b in match if b != a
    )
    leader_game = next(g for g in games if 1 in g)
    assert leader_game in (frozenset((1, 3)), frozenset((1, 4))), (
        f"Unexpected Round 4 leader pairing: {sorted(leader_game)}"
    )
    assert max(g.score_difference for g in plan.games) <= 0.5, (
        "Score-First should prefer a repeat-free complete pairing with only 0.5-point gaps; "
        f"proposed pairs: {sorted(sorted(g) for g in games)}"
    )
