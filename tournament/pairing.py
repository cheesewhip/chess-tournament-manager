"""Pure pairing logic, deliberately independent from SQLite and Streamlit.

This milestone implements only the standard first-round procedure described in
US Chess rules 28A and 28J. Multi-round score groups, transpositions, color
history, repeat-opponent prevention, late entrants, and the other Rules 27-29
exceptions belong in later engine stages.
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import MutableSequence, Sequence
from typing import Protocol, TypeVar

from .models import Color, PairingGame, Player, RoundOnePlan


class PairingError(ValueError):
    pass


T = TypeVar("T")


class ShuffleSource(Protocol):
    def shuffle(self, x: MutableSequence[T]) -> None: ...


def rank_first_round_players(
    players: Sequence[Player], rng: ShuffleSource | None = None
) -> list[Player]:
    """Rank rated players high-to-low, then unrated players.

    Rule 28A calls for random ordering within equal-rating groups and within the
    unrated group. Supplying ``random.Random(seed)`` makes tests reproducible;
    production uses ``SystemRandom``.
    """

    shuffler: ShuffleSource = rng or random.SystemRandom()
    rated_groups: dict[int, list[Player]] = defaultdict(list)
    unrated: list[Player] = []
    seen_ids: set[int] = set()

    for player in players:
        if player.id in seen_ids:
            raise PairingError(f"Duplicate player id: {player.id}")
        seen_ids.add(player.id)
        if not player.active:
            continue
        if player.is_unrated:
            unrated.append(player)
        elif player.rating is None:
            raise PairingError(f"Rated player {player.id} has no rating")
        else:
            rated_groups[player.rating].append(player)

    ranked: list[Player] = []
    for rating in sorted(rated_groups, reverse=True):
        group = rated_groups[rating]
        shuffler.shuffle(group)
        ranked.extend(group)
    shuffler.shuffle(unrated)
    ranked.extend(unrated)
    return ranked


def select_first_round_full_point_bye(
    ranked_players: Sequence[Player],
    ineligible_player_ids: frozenset[int] = frozenset(),
) -> Player:
    """Choose the lowest-ranked eligible rated player, then an eligible unrated.

    If every player is marked ineligible, a bye remains necessary and the normal
    ranking fallback is used.
    """

    if not ranked_players:
        raise PairingError("Cannot select a bye from an empty field")
    eligible = [
        player for player in ranked_players if player.id not in ineligible_player_ids
    ]
    candidates = eligible or list(ranked_players)
    for player in reversed(candidates):
        if not player.is_unrated:
            return player
    return candidates[-1]


def make_first_round_pairings(
    players: Sequence[Player],
    first_board_top_color: Color = "white",
    rng: ShuffleSource | None = None,
    full_point_bye_ineligible_ids: frozenset[int] = frozenset(),
) -> RoundOnePlan:
    """Create standard top-half/bottom-half round-one pairings.

    The caller must remove players taking requested zero- or half-point byes
    before invoking this function.
    """

    if first_board_top_color not in ("white", "black"):
        raise PairingError("First-board top color must be 'white' or 'black'")

    ranked = rank_first_round_players(players, rng)
    return make_first_round_pairings_from_ranked(
        ranked,
        first_board_top_color=first_board_top_color,
        full_point_bye_ineligible_ids=full_point_bye_ineligible_ids,
    )


def make_first_round_pairings_from_ranked(
    ranked_players: Sequence[Player],
    *,
    first_board_top_color: Color = "white",
    full_point_bye_ineligible_ids: frozenset[int] = frozenset(),
    pairing_number_player_ids: tuple[int, ...] | None = None,
) -> RoundOnePlan:
    """Pair an already-ranked field while preserving event pairing numbers."""

    if first_board_top_color not in ("white", "black"):
        raise PairingError("First-board top color must be 'white' or 'black'")

    ranked = list(ranked_players)
    if len({player.id for player in ranked}) != len(ranked):
        raise PairingError("Ranked player list contains duplicate players")
    if any(not player.active for player in ranked):
        raise PairingError("Ranked player list contains an inactive player")
    ranked_ids = tuple(player.id for player in ranked)
    automatic_bye: Player | None = None

    if len(ranked) % 2:
        automatic_bye = select_first_round_full_point_bye(
            ranked, full_point_bye_ineligible_ids
        )
        ranked = [player for player in ranked if player.id != automatic_bye.id]

    midpoint = len(ranked) // 2
    upper = ranked[:midpoint]
    lower = ranked[midpoint:]
    games: list[PairingGame] = []

    for index, (top, bottom) in enumerate(zip(upper, lower, strict=True)):
        top_gets_white = (first_board_top_color == "white") == (index % 2 == 0)
        white, black = (top, bottom) if top_gets_white else (bottom, top)
        games.append(
            PairingGame(
                board_number=index + 1,
                white_player_id=white.id,
                black_player_id=black.id,
                top_seed_player_id=top.id,
            )
        )

    return RoundOnePlan(
        ranked_player_ids=pairing_number_player_ids or ranked_ids,
        games=tuple(games),
        automatic_bye_player_id=automatic_bye.id if automatic_bye else None,
    )

