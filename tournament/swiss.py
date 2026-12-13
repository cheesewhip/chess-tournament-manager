"""Pure later-round Score-First Swiss pairing search.

The engine has no SQLite or Streamlit dependency. It optimizes complete
pairing proposals lexicographically and returns diagnostics whenever a
director should review an exception. Score-First Swiss is an application
policy, not a claim of complete US Chess pairing compliance.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from math import isclose
from typing import Literal

from .color_history import due_color_from_history


Color = Literal["white", "black"]
DiagnosticLevel = Literal["info", "warning"]
SearchMode = Literal["exact", "backtracking"]
PairingPolicy = Literal["score_first"]
ScoreGroupPolicyAlias = Literal["standard", "prefer_adjacent"]
UnratedByeCategory = Literal["pending_rating", "new_player", "unknown"]
SwitchKind = Literal["natural", "transposition", "interchange"]
_Cost = tuple[int, ...]
_Match = tuple[int, int, Color, Color]
_ZERO_COST: _Cost = (0,) * 19


class SwissPairingError(ValueError):
    pass


@dataclass(frozen=True)
class SwissPlayerState:
    player_id: int
    pairing_number: int
    rating: int | None
    score: float
    is_unrated: bool = False
    active: bool = True
    eligible_this_round: bool = True
    played_opponents: frozenset[int] = frozenset()
    unplayed_opponents: frozenset[int] = frozenset()
    color_history: tuple[Color | None, ...] = ()
    full_point_byes: int = 0
    unplayed_forfeit_wins: int = 0
    committed_half_point_bye: bool = False
    is_late_entry: bool = False
    unrated_bye_category: UnratedByeCategory | None = None


@dataclass(frozen=True)
class SwissPairingSettings:
    allow_repeat_if_unavoidable: bool = False
    allow_rating_limit_exception: bool = False
    restricted_pairs: tuple[tuple[int, int], ...] = ()
    exact_search_player_limit: int = 20
    max_backtracking_nodes: int = 250_000
    pairing_policy: str = "score_first"
    score_group_policy: ScoreGroupPolicyAlias | None = None

    def __post_init__(self) -> None:
        legacy_policies = {
            "score_first",
            "uscf_standard",
            "club_closer_scores",
        }
        if self.pairing_policy not in legacy_policies:
            raise SwissPairingError("Unknown Swiss pairing policy.")
        if self.score_group_policy not in (None, "standard", "prefer_adjacent"):
            raise SwissPairingError("Unknown score-group policy alias.")
        # Former public policy names remain accepted only as input compatibility.
        # They no longer select different algorithms.
        object.__setattr__(self, "pairing_policy", "score_first")


@dataclass(frozen=True)
class SwissPairingRequest:
    tournament_id: int
    round_number: int
    total_rounds: int
    players: tuple[SwissPlayerState, ...]
    settings: SwissPairingSettings = SwissPairingSettings()


@dataclass(frozen=True)
class SwissPairingDiagnostic:
    level: DiagnosticLevel
    code: str
    message: str
    player_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class SwissProposedGame:
    board_number: int
    white_player_id: int
    black_player_id: int
    white_due_color: Color | None
    black_due_color: Color | None
    white_score: float
    black_score: float
    score_difference: float
    is_floater_pairing: bool
    explanation: str


@dataclass(frozen=True)
class SwissPairingPlan:
    tournament_id: int
    round_number: int
    games: tuple[SwissProposedGame, ...]
    full_point_bye_player_id: int | None
    diagnostics: tuple[SwissPairingDiagnostic, ...]
    search_mode: SearchMode
    pairing_policy: PairingPolicy
    cost: _Cost

    @property
    def requires_director_review(self) -> bool:
        return any(item.level == "warning" for item in self.diagnostics)

    @property
    def maximum_score_difference(self) -> float:
        return self.cost[1] / 2

    @property
    def total_score_difference(self) -> float:
        return self.cost[2] / 2


@dataclass(frozen=True)
class _SearchContext:
    players: dict[int, SwissPlayerState]
    rank_index: dict[int, int]
    group_positions: dict[int, tuple[int, int]]
    restricted_pairs: frozenset[tuple[int, int]]
    settings: SwissPairingSettings


@dataclass(frozen=True)
class _SwitchDetails:
    kind: SwitchKind
    rating_change: int
    unrated_exempt: bool = False


def _rank_key(player: SwissPlayerState) -> tuple[float, int, int]:
    return (
        -player.score,
        player.pairing_number,
        player.player_id,
    )


def _group_rank_key(player: SwissPlayerState) -> tuple[int, int]:
    return (
        player.pairing_number,
        player.player_id,
    )


def _validate_request(request: SwissPairingRequest) -> None:
    if request.round_number < 2:
        raise SwissPairingError("Later-round Swiss pairing starts with round 2.")
    if request.total_rounds < request.round_number:
        raise SwissPairingError("Pairing round exceeds the configured tournament length.")
    if request.settings.exact_search_player_limit < 2:
        raise SwissPairingError("Exact-search player limit must be at least 2.")
    if request.settings.max_backtracking_nodes < 1:
        raise SwissPairingError("Backtracking node limit must be positive.")
    if request.settings.pairing_policy != "score_first":
        raise SwissPairingError("Unknown Swiss pairing policy.")

    player_ids = [player.player_id for player in request.players]
    pairing_numbers = [player.pairing_number for player in request.players]
    if len(player_ids) != len(set(player_ids)):
        raise SwissPairingError("Player IDs must be unique.")
    if len(pairing_numbers) != len(set(pairing_numbers)):
        raise SwissPairingError("Pairing numbers must be unique.")
    known_ids = set(player_ids)
    for player in request.players:
        if player.player_id <= 0 or player.pairing_number <= 0:
            raise SwissPairingError("Player IDs and pairing numbers must be positive.")
        if player.score < 0 or not isclose(player.score * 2, round(player.score * 2)):
            raise SwissPairingError("Scores must be non-negative half-point values.")
        if player.is_unrated:
            if player.rating is not None:
                raise SwissPairingError("An unrated player must not have a rating.")
        elif player.rating is None:
            raise SwissPairingError("A rated player must have a rating.")
        if not player.is_unrated and player.unrated_bye_category is not None:
            raise SwissPairingError(
                "Only an unrated player may have an unrated bye category."
            )
        if player.unrated_bye_category not in (
            None,
            "pending_rating",
            "new_player",
            "unknown",
        ):
            raise SwissPairingError("Unknown unrated full-point-bye category.")
        if player.rating is not None and not 0 <= player.rating <= 4000:
            raise SwissPairingError("Ratings must be between 0 and 4000.")
        if player.full_point_byes < 0 or player.unplayed_forfeit_wins < 0:
            raise SwissPairingError("Bye and forfeit counts cannot be negative.")
        if any(color not in ("white", "black", None) for color in player.color_history):
            raise SwissPairingError("Color history contains an unknown color.")
        if player.player_id in player.played_opponents:
            raise SwissPairingError("A player cannot be their own prior opponent.")
        if player.player_id in player.unplayed_opponents:
            raise SwissPairingError("A player cannot be their own unplayed opponent.")
        if not player.played_opponents.issubset(known_ids):
            raise SwissPairingError("Played-opponent history contains an unknown player.")
        if not player.unplayed_opponents.issubset(known_ids):
            raise SwissPairingError("Unplayed-opponent history contains an unknown player.")
        if player.played_opponents & player.unplayed_opponents:
            raise SwissPairingError(
                "An opponent cannot be both played and unplayed in the same history."
            )
    players_by_id = {player.player_id: player for player in request.players}
    for player in request.players:
        if any(
            player.player_id not in players_by_id[opponent_id].played_opponents
            for opponent_id in player.played_opponents
        ):
            raise SwissPairingError("Played-opponent history must be symmetric.")
        if any(
            player.player_id
            not in players_by_id[opponent_id].unplayed_opponents
            for opponent_id in player.unplayed_opponents
        ):
            raise SwissPairingError("Unplayed-opponent history must be symmetric.")
    for left, right in request.settings.restricted_pairs:
        if left == right or left not in known_ids or right not in known_ids:
            raise SwissPairingError("Restricted pairs must contain two known players.")


def due_color(player: SwissPlayerState) -> Color | None:
    """Return the Rule 29E3 due color, ignoring unplayed rounds."""

    return due_color_from_history(player.color_history)


def _opposite(color: Color) -> Color:
    return "black" if color == "white" else "white"


def _played_colors(player: SwissPlayerState) -> tuple[Color, ...]:
    return tuple(color for color in player.color_history if color is not None)


def _assigned_color_cost(
    player: SwissPlayerState, assigned: Color
) -> tuple[int, int, int, int, int]:
    played = _played_colors(player)
    previous_whites = played.count("white")
    previous_blacks = played.count("black")
    whites = previous_whites + int(assigned == "white")
    blacks = previous_blacks + int(assigned == "black")
    three_in_series = int(len(played) >= 2 and played[-2:] == (assigned, assigned))
    severe_imbalance = int(abs(whites - blacks) > 1)
    expected = due_color(player)
    equalization_miss = int(
        previous_whites != previous_blacks
        and expected is not None
        and assigned != expected
    )
    alternation_miss = int(
        previous_whites == previous_blacks
        and expected is not None
        and assigned != expected
    )
    latest_color_miss = int(bool(played) and played[-1] == assigned)
    return (
        three_in_series,
        severe_imbalance,
        equalization_miss,
        alternation_miss,
        latest_color_miss,
    )


def _latest_history_miss(
    left: SwissPlayerState,
    right: SwissPlayerState,
    left_color: Color,
    right_color: Color,
) -> int:
    length = max(len(left.color_history), len(right.color_history))
    for index in range(length - 1, -1, -1):
        left_previous = left.color_history[index] if index < len(left.color_history) else None
        right_previous = right.color_history[index] if index < len(right.color_history) else None
        if left_previous == right_previous:
            continue
        misses = 0
        if left_previous is not None:
            misses += int(left_color != _opposite(left_previous))
        if right_previous is not None:
            misses += int(right_color != _opposite(right_previous))
        return misses
    return 0


def _orientation_cost(
    left: SwissPlayerState,
    right: SwissPlayerState,
    left_color: Color,
    right_color: Color,
    rank_index: dict[int, int],
) -> tuple[int, int, int, int, int, int, int]:
    left_cost = _assigned_color_cost(left, left_color)
    right_cost = _assigned_color_cost(right, right_color)
    latest_miss = _latest_history_miss(left, right, left_color, right_color)

    left_due = due_color(left)
    right_due = due_color(right)
    rank_priority_miss = 0
    if left_due is not None and left_due == right_due:
        higher = left if rank_index[left.player_id] < rank_index[right.player_id] else right
        higher_color = left_color if higher is left else right_color
        rank_priority_miss = int(higher_color != left_due)
    elif left_due is None and right_due is None and not _played_colors(left) and not _played_colors(right):
        higher = left if rank_index[left.player_id] < rank_index[right.player_id] else right
        higher_color = left_color if higher is left else right_color
        rank_priority_miss = int(higher_color != "white")

    return (
        left_cost[0] + right_cost[0],
        left_cost[1] + right_cost[1],
        left_cost[2] + right_cost[2],
        left_cost[3] + right_cost[3],
        left_cost[4] + right_cost[4],
        latest_miss,
        rank_priority_miss,
    )


def _assign_colors(
    left: SwissPlayerState,
    right: SwissPlayerState,
    rank_index: dict[int, int],
) -> tuple[Color, Color, tuple[int, int, int, int, int, int, int]]:
    left_white = _orientation_cost(
        left, right, "white", "black", rank_index
    )
    left_black = _orientation_cost(
        left, right, "black", "white", rank_index
    )
    if left_white < left_black:
        return "white", "black", left_white
    if left_black < left_white:
        return "black", "white", left_black
    if rank_index[left.player_id] < rank_index[right.player_id]:
        return "white", "black", left_white
    return "black", "white", left_black


def _canonical_pair(left_id: int, right_id: int) -> tuple[int, int]:
    return (left_id, right_id) if left_id < right_id else (right_id, left_id)


def _score_group_half_cost(
    left_position: int,
    right_position: int,
    group_size: int,
) -> tuple[int, int]:
    """Return upper/lower and natural-order costs for a score-group pair.

    For an odd group, the standard residual bracket can result from its bottom
    player floating out or its top compatible player receiving the floater from
    above. Both standard edge brackets are considered; constraints may later
    force a nonstandard floater, which is reported separately.
    """

    if group_size < 2:
        return 0, 0
    removal_candidates: tuple[int | None, ...] = (
        (None,) if group_size % 2 == 0 else (0, group_size - 1)
    )
    candidates: list[tuple[int, int]] = []
    for removed in removal_candidates:
        if removed in (left_position, right_position):
            continue
        effective_size = group_size - int(removed is not None)
        left = left_position - int(removed is not None and left_position > removed)
        right = right_position - int(
            removed is not None and right_position > removed
        )
        midpoint = effective_size // 2
        left_upper = left < midpoint
        right_upper = right < midpoint
        candidates.append(
            (
                int(left_upper == right_upper),
                abs(abs(left - right) - midpoint),
            )
        )
    return min(candidates, default=(1, group_size))


def _build_context(players: tuple[SwissPlayerState, ...], settings: SwissPairingSettings) -> _SearchContext:
    ranked = sorted(players, key=_rank_key)
    rank_index = {player.player_id: index for index, player in enumerate(ranked)}
    groups: dict[float, list[SwissPlayerState]] = {}
    for player in ranked:
        groups.setdefault(player.score, []).append(player)
    group_positions: dict[int, tuple[int, int]] = {}
    for group in groups.values():
        ordered = sorted(group, key=_group_rank_key)
        for index, player in enumerate(ordered):
            group_positions[player.player_id] = (index, len(ordered))
    restricted = frozenset(
        _canonical_pair(left, right) for left, right in settings.restricted_pairs
    )
    return _SearchContext(
        players={player.player_id: player for player in players},
        rank_index=rank_index,
        group_positions=group_positions,
        restricted_pairs=restricted,
        settings=settings,
    )


def _switch_details(
    context: _SearchContext,
    left_id: int,
    right_id: int,
    baseline_mates: dict[int, int] | None,
) -> _SwitchDetails:
    if baseline_mates is None or baseline_mates.get(left_id) == right_id:
        return _SwitchDetails("natural", 0)

    left = context.players[left_id]
    right = context.players[right_id]
    left_baseline = context.players[baseline_mates[left_id]]
    right_baseline = context.players[baseline_mates[right_id]]

    def switch_difference(
        first: SwissPlayerState, second: SwissPlayerState
    ) -> tuple[int, bool]:
        if first.is_unrated or second.is_unrated:
            return 0, True
        assert first.rating is not None and second.rating is not None
        return abs(first.rating - second.rating), False

    alternatives = (
        switch_difference(left_baseline, right),
        switch_difference(left, right_baseline),
    )
    rating_change, unrated_exempt = min(
        alternatives, key=lambda item: (item[0], not item[1])
    )

    kind: SwitchKind = "transposition"
    if left.score == right.score:
        left_position, group_size = context.group_positions[left_id]
        right_position, _ = context.group_positions[right_id]
        midpoint = group_size // 2
        if (left_position < midpoint) == (right_position < midpoint):
            kind = "interchange"
    return _SwitchDetails(kind, rating_change, unrated_exempt)


def _edge(
    context: _SearchContext,
    left_id: int,
    right_id: int,
    *,
    allow_repeats: bool,
    baseline_mates: dict[int, int] | None = None,
    color_aware: bool = True,
) -> tuple[_Cost, _Match] | None:
    if _canonical_pair(left_id, right_id) in context.restricted_pairs:
        return None
    left = context.players[left_id]
    right = context.players[right_id]
    repeated = right_id in left.played_opponents or left_id in right.played_opponents
    if repeated and not allow_repeats:
        return None

    left_color, right_color, color_cost = _assign_colors(
        left, right, context.rank_index
    )
    cross_group = int(left.score != right.score)
    score_gap = int(round(abs(left.score - right.score) * 2))
    floater_penalty = 0
    half_violation = 0
    natural_deviation = 0
    left_position, left_group_size = context.group_positions[left_id]
    right_position, right_group_size = context.group_positions[right_id]
    if cross_group:
        higher, lower = (left, right) if left.score > right.score else (right, left)
        high_position, high_size = context.group_positions[higher.player_id]
        low_position, _ = context.group_positions[lower.player_id]
        floater_penalty = (high_size - 1 - high_position) + low_position
    elif left_group_size == right_group_size:
        half_violation, natural_deviation = _score_group_half_cost(
            left_position, right_position, left_group_size
        )

    if not color_aware:
        cost: _Cost = (
            int(repeated),
            score_gap,  # aggregated with max(), not addition
            score_gap,  # total score difference
            cross_group,
            0,  # over-200 violation
            0,  # third consecutive color
            0,  # severe color imbalance
            0,  # over-80 violation
            0,  # equalization miss
            0,  # alternation miss
            0,  # latest-history miss
            0,  # rank-priority miss
            floater_penalty,
            0,  # within-80 interchange
            0,  # over-80 rating amount
            0,  # within-80 rating amount
            0,  # adjusted edges
            half_violation,
            natural_deviation,
        )
        return cost, (left_id, right_id, left_color, right_color)

    switch = _switch_details(context, left_id, right_id, baseline_mates)
    adjusted = switch.kind != "natural"
    rating_over_200 = adjusted and switch.rating_change > 200
    rating_over_80 = adjusted and switch.rating_change > 80
    enforce_limits = not context.settings.allow_rating_limit_exception
    over_200 = int(rating_over_200 and enforce_limits)
    over_80 = int(rating_over_80 and enforce_limits)
    within_80_interchange = int(
        adjusted
        and switch.kind == "interchange"
        and switch.rating_change <= 80
    )
    over_80_amount = switch.rating_change if rating_over_80 else 0
    within_80_amount = (
        switch.rating_change if adjusted and not rating_over_80 else 0
    )
    cost = (
        int(repeated),
        score_gap,  # aggregated with max(), not addition
        score_gap,  # total score difference
        cross_group,
        over_200,
        color_cost[0],
        color_cost[1],
        over_80,
        color_cost[2],
        color_cost[3],
        color_cost[5],
        color_cost[6],
        floater_penalty,
        within_80_interchange,
        over_80_amount,
        within_80_amount,
        int(adjusted),
        half_violation,
        natural_deviation,
    )
    return cost, (left_id, right_id, left_color, right_color)


def _add_cost(left: _Cost, right: _Cost) -> _Cost:
    return (
        left[0] + right[0],
        max(left[1], right[1]),
        left[2] + right[2],
        *(a + b for a, b in zip(left[3:], right[3:], strict=True)),
    )


def _match_signature(matches: tuple[_Match, ...], context: _SearchContext) -> tuple[tuple[int, int, str], ...]:
    return tuple(
        sorted(
            (
                min(
                    context.players[left].pairing_number,
                    context.players[right].pairing_number,
                ),
                max(
                    context.players[left].pairing_number,
                    context.players[right].pairing_number,
                ),
                left_color,
            )
            for left, right, left_color, _ in matches
        )
    )


def _solve_exact(
    context: _SearchContext,
    player_ids: tuple[int, ...],
    *,
    allow_repeats: bool,
    baseline_mates: dict[int, int] | None = None,
    color_aware: bool = True,
) -> tuple[_Cost, tuple[_Match, ...]] | None:
    ordered_ids = tuple(sorted(player_ids, key=context.rank_index.__getitem__))

    @lru_cache(maxsize=None)
    def solve(remaining: tuple[int, ...]) -> tuple[_Cost, tuple[_Match, ...]] | None:
        if not remaining:
            return _ZERO_COST, ()
        left_id = remaining[0]
        best: tuple[_Cost, tuple[_Match, ...]] | None = None
        for index in range(1, len(remaining)):
            right_id = remaining[index]
            edge = _edge(
                context,
                left_id,
                right_id,
                allow_repeats=allow_repeats,
                baseline_mates=baseline_mates,
                color_aware=color_aware,
            )
            if edge is None:
                continue
            edge_cost, match = edge
            tail = remaining[1:index] + remaining[index + 1 :]
            subplan = solve(tail)
            if subplan is None:
                continue
            cost = _add_cost(edge_cost, subplan[0])
            matches = (match,) + subplan[1]
            if best is None or (cost, _match_signature(matches, context)) < (
                best[0],
                _match_signature(best[1], context),
            ):
                best = cost, matches
        return best

    return solve(ordered_ids)


def _solve_backtracking(
    context: _SearchContext,
    player_ids: tuple[int, ...],
    *,
    allow_repeats: bool,
    node_limit: int,
    baseline_mates: dict[int, int] | None = None,
    color_aware: bool = True,
) -> tuple[_Cost, tuple[_Match, ...]] | None:
    cache: dict[
        tuple[int, ...], tuple[_Cost, tuple[_Match, ...]] | None
    ] = {}
    nodes = 0

    def solve(remaining: tuple[int, ...]) -> tuple[_Cost, tuple[_Match, ...]] | None:
        nonlocal nodes
        if not remaining:
            return _ZERO_COST, ()
        canonical = tuple(sorted(remaining, key=context.rank_index.__getitem__))
        if canonical in cache:
            return cache[canonical]
        nodes += 1
        if nodes > node_limit:
            raise SwissPairingError(
                "Pairing search could not prove a globally optimal complete "
                "pairing within its safety limit; no proposal was generated."
            )

        choices: list[tuple[int, int, int, list[tuple[_Cost, _Match, int]]]] = []
        for left_id in canonical:
            opponents: list[tuple[_Cost, _Match, int]] = []
            for right_id in canonical:
                if left_id == right_id:
                    continue
                edge = _edge(
                    context,
                    left_id,
                    right_id,
                    allow_repeats=allow_repeats,
                    baseline_mates=baseline_mates,
                    color_aware=color_aware,
                )
                if edge is not None:
                    opponents.append((edge[0], edge[1], right_id))
            opponents.sort(
                key=lambda item: (item[0], context.rank_index[item[2]])
            )
            choices.append(
                (
                    len(opponents),
                    context.rank_index[left_id],
                    left_id,
                    opponents,
                )
            )
        choices.sort(key=lambda item: (item[0], item[1]))
        _, _, left_id, opponents = choices[0]
        best: tuple[_Cost, tuple[_Match, ...]] | None = None
        for edge_cost, match, right_id in opponents:
            tail = tuple(
                player_id
                for player_id in canonical
                if player_id not in (left_id, right_id)
            )
            subplan = solve(tail)
            if subplan is not None:
                cost = _add_cost(edge_cost, subplan[0])
                matches = (match,) + subplan[1]
                if best is None or (cost, _match_signature(matches, context)) < (
                    best[0],
                    _match_signature(best[1], context),
                ):
                    best = cost, matches
        cache[canonical] = best
        return best

    return solve(tuple(player_ids))


def _solve_players(
    players: tuple[SwissPlayerState, ...],
    settings: SwissPairingSettings,
) -> tuple[
    _Cost,
    tuple[_Match, ...],
    SearchMode,
    bool,
    dict[int, int],
] | None:
    context = _build_context(players, settings)
    player_ids = tuple(player.player_id for player in players)
    exact = len(players) <= settings.exact_search_player_limit

    def search(
        allow_repeats: bool,
        *,
        baseline_mates: dict[int, int] | None,
        color_aware: bool,
    ):
        if exact:
            return _solve_exact(
                context,
                player_ids,
                allow_repeats=allow_repeats,
                baseline_mates=baseline_mates,
                color_aware=color_aware,
            )
        return _solve_backtracking(
            context,
            player_ids,
            allow_repeats=allow_repeats,
            node_limit=settings.max_backtracking_nodes,
            baseline_mates=baseline_mates,
            color_aware=color_aware,
        )

    def run(allow_repeats: bool):
        baseline = search(
            allow_repeats,
            baseline_mates=None,
            color_aware=False,
        )
        if baseline is None:
            return None
        baseline_mates = {
            player_id: opponent_id
            for left_id, right_id, _, _ in baseline[1]
            for player_id, opponent_id in (
                (left_id, right_id),
                (right_id, left_id),
            )
        }
        result = search(
            allow_repeats,
            baseline_mates=baseline_mates,
            color_aware=True,
        )
        if result is None:
            return None
        return result[0], result[1], baseline_mates

    result = run(False)
    repeats_used = False
    if result is None and settings.allow_repeat_if_unavoidable:
        result = run(True)
        repeats_used = result is not None
    if result is None:
        return None
    return (
        result[0],
        result[1],
        "exact" if exact else "backtracking",
        repeats_used,
        result[2],
    )


def _bye_candidates(players: tuple[SwissPlayerState, ...]) -> list[SwissPlayerState]:
    """Return Rule 28L candidates from the lowest eligible score group only."""

    groups: dict[float, list[SwissPlayerState]] = {}
    for player in players:
        groups.setdefault(player.score, []).append(player)

    for score in sorted(groups):
        group = groups[score]
        eligible = [
            player
            for player in group
            if player.full_point_byes == 0
            and player.unplayed_forfeit_wins == 0
        ]
        if not eligible:
            continue

        without_half_point_commitment = [
            player
            for player in eligible
            if not player.committed_half_point_bye
        ]
        pool = without_half_point_commitment or eligible
        rated = sorted(
            (player for player in pool if not player.is_unrated),
            key=lambda player: (
                player.rating if player.rating is not None else -1,
                -player.pairing_number,
                player.player_id,
            ),
        )
        pending_rating = sorted(
            (
                player
                for player in pool
                if player.is_unrated
                and player.unrated_bye_category == "pending_rating"
            ),
            key=lambda player: (-player.pairing_number, player.player_id),
        )
        new_players = sorted(
            (
                player
                for player in pool
                if player.is_unrated
                and player.unrated_bye_category == "new_player"
            ),
            key=lambda player: (-player.pairing_number, player.player_id),
        )
        unknown_unrated = sorted(
            (
                player
                for player in pool
                if player.is_unrated
                and player.unrated_bye_category in (None, "unknown")
            ),
            key=lambda player: (-player.pairing_number, player.player_id),
        )
        candidates = rated + pending_rating + unknown_unrated + new_players
        if candidates:
            return candidates
    return []


def _pairing_explanation(
    left: SwissPlayerState,
    right: SwissPlayerState,
) -> str:
    if left.score == right.score:
        return f"Same score group ({left.score:.1f})."

    higher, lower = (left, right) if left.score > right.score else (right, left)
    prefix = (
        f"Pairing number {higher.pairing_number} ({higher.score:.1f}) was "
        f"floated to pairing number {lower.pairing_number} ({lower.score:.1f}). "
    )
    return prefix + (
        "The complete-field Score-First Swiss search first minimizes the round's "
        "largest score gap, then its total score gap, before applying structural "
        "and color tie-breakers."
    )


def _diagnostics(
    request: SwissPairingRequest,
    eligible: tuple[SwissPlayerState, ...],
    matches: tuple[_Match, ...],
    *,
    bye_player: SwissPlayerState | None,
    preferred_bye: SwissPlayerState | None,
    search_mode: SearchMode,
    repeats_used: bool,
    baseline_mates: dict[int, int],
) -> list[SwissPairingDiagnostic]:
    diagnostics: list[SwissPairingDiagnostic] = []
    context = _build_context(eligible, request.settings)
    baseline_pairs = {
        _canonical_pair(player_id, opponent_id)
        for player_id, opponent_id in baseline_mates.items()
    }
    baseline_severe = sum(
        _assign_colors(
            context.players[left_id],
            context.players[right_id],
            context.rank_index,
        )[2][1]
        for left_id, right_id in baseline_pairs
    )
    final_severe = sum(
        _assigned_color_cost(context.players[left_id], left_color)[1]
        + _assigned_color_cost(context.players[right_id], right_color)[1]
        for left_id, right_id, left_color, right_color in matches
    )
    applicable_switch_limit = 200 if final_severe < baseline_severe else 80
    if search_mode == "backtracking":
        diagnostics.append(
            SwissPairingDiagnostic(
                "info",
                "large_field_backtracking",
                "The field exceeded the dynamic-programming limit; bounded exhaustive backtracking proved this complete-field optimum.",
            )
        )
    if repeats_used:
        diagnostics.append(
            SwissPairingDiagnostic(
                "warning",
                "repeat_opponent_exception",
                "No repeat-free complete matching was found; at least one repeat opponent was used.",
            )
        )
    if bye_player is not None:
        diagnostics.append(
            SwissPairingDiagnostic(
                "info",
                "full_point_bye",
                f"Pairing number {bye_player.pairing_number} receives the proposed full-point bye.",
                (bye_player.player_id,),
            )
        )
        if preferred_bye is not None and bye_player.player_id != preferred_bye.player_id:
            diagnostics.append(
                SwissPairingDiagnostic(
                    "warning",
                    "bye_candidate_adjusted",
                    "The nominal lowest bye candidate was skipped so the remaining field could be paired legally.",
                    (preferred_bye.player_id, bye_player.player_id),
                )
            )
        if bye_player.committed_half_point_bye:
            diagnostics.append(
                SwissPairingDiagnostic(
                    "warning",
                    "bye_after_half_point_commitment",
                    "The proposed recipient has taken or committed to a half-point bye; review Rule 28L4.",
                    (bye_player.player_id,),
                )
            )
        if bye_player.is_unrated:
            category = bye_player.unrated_bye_category or "unknown"
            if category == "pending_rating":
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "info",
                        "pending_rating_full_point_bye",
                        "The proposed unrated recipient is marked as awaiting a published US Chess rating under Rule 28L2.",
                        (bye_player.player_id,),
                    )
                )
            elif category == "new_player":
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "warning" if request.total_rounds == 4 else "info",
                        "new_player_full_point_bye",
                        (
                            "The proposed recipient is a new unrated player."
                            + (
                                " Review the four-round-event exception and prize judgment in Rule 28L5."
                                if request.total_rounds == 4
                                else " Rule 28L2 permits this only after the rated and rating-pending categories are exhausted."
                            )
                        ),
                        (bye_player.player_id,),
                    )
                )
            else:
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "warning",
                        "unknown_unrated_bye_category",
                        "Verify whether this unrated player is rating-pending or new before confirming the Rule 28L2 bye.",
                        (bye_player.player_id,),
                    )
                )

    for left_id, right_id, left_color, right_color in matches:
        left = context.players[left_id]
        right = context.players[right_id]
        if left.score != right.score:
            explanation = _pairing_explanation(
                left, right
            )
            diagnostics.append(
                SwissPairingDiagnostic(
                    "info",
                    "score_group_floater",
                    explanation,
                    (left_id, right_id),
                )
            )
            score_difference = abs(left.score - right.score)
            if score_difference > 0.5:
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "info",
                        "large_score_difference",
                        (
                            f"Informational review: pairing numbers "
                            f"{left.pairing_number} and {right.pairing_number} "
                            f"are {score_difference:.1f} points apart. The global "
                            "search found no feasible complete pairing with a "
                            "smaller maximum gap under the configured hard constraints."
                        ),
                        (left_id, right_id),
                    )
                )
        if right_id in left.played_opponents or left_id in right.played_opponents:
            diagnostics.append(
                SwissPairingDiagnostic(
                    "warning",
                    "repeat_opponent",
                    "This proposal repeats a previously played opponent.",
                    (left_id, right_id),
                )
            )
        switch = _switch_details(
            context, left_id, right_id, baseline_mates
        )
        if switch.kind == "natural" and left.score == right.score:
            left_position, group_size = context.group_positions[left_id]
            right_position, right_group_size = context.group_positions[right_id]
            if group_size == right_group_size and group_size % 2 == 0:
                midpoint = group_size // 2
                same_half = (left_position < midpoint) == (
                    right_position < midpoint
                )
                if same_half or abs(left_position - right_position) != midpoint:
                    diagnostics.append(
                        SwissPairingDiagnostic(
                            "info",
                            "interchange" if same_half else "transposition",
                            (
                                "A structural interchange was required before color adjustment."
                                if same_half
                                else "A structural transposition was required before color adjustment."
                            ),
                            (left_id, right_id),
                        )
                    )
        if switch.kind != "natural":
            diagnostics.append(
                SwissPairingDiagnostic(
                    "info",
                    switch.kind,
                    (
                        f"{'An' if switch.kind == 'interchange' else 'A'} "
                        f"{switch.kind} from the natural legal pairing was used "
                        f"(Rule 29E5 rating change: {switch.rating_change} points"
                        + (
                            ", unrated switch exemption)."
                            if switch.unrated_exempt
                            else ")."
                        )
                    ),
                    (left_id, right_id),
                )
            )
            if (
                switch.rating_change > applicable_switch_limit
                and request.settings.allow_rating_limit_exception
            ):
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "warning",
                        "rating_limit_exception",
                        (
                            f"This color switch exceeds the applicable "
                            f"{applicable_switch_limit}-point limit; director discretion "
                            "under Rule 29E5c or an announced variation is required."
                        ),
                        (left_id, right_id),
                    )
                )
        for player, assigned in ((left, left_color), (right, right_color)):
            color_cost = _assigned_color_cost(player, assigned)
            if color_cost[0]:
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "warning",
                        "third_same_color",
                        f"Pairing number {player.pairing_number} would receive the same color three played games in succession.",
                        (player.player_id,),
                    )
                )
            if color_cost[1]:
                diagnostics.append(
                    SwissPairingDiagnostic(
                        "warning",
                        "color_imbalance",
                        f"Pairing number {player.pairing_number} would have a color imbalance greater than one.",
                        (player.player_id,),
                    )
                )
    return diagnostics


def generate_swiss_pairings(request: SwissPairingRequest) -> SwissPairingPlan:
    """Generate an immutable later-round proposal using deterministic search."""

    _validate_request(request)
    eligible = tuple(
        sorted(
            (
                player
                for player in request.players
                if player.active and player.eligible_this_round
            ),
            key=_rank_key,
        )
    )
    if not eligible:
        return SwissPairingPlan(
            tournament_id=request.tournament_id,
            round_number=request.round_number,
            games=(),
            full_point_bye_player_id=None,
            diagnostics=(
                SwissPairingDiagnostic(
                    "info",
                    "empty_eligible_field",
                    "No active player is eligible for pairing in this round.",
                ),
            ),
            search_mode="exact",
            pairing_policy=request.settings.pairing_policy,
            cost=_ZERO_COST,
        )

    bye_candidates: list[SwissPlayerState | None]
    if len(eligible) % 2:
        candidates = _bye_candidates(eligible)
        if not candidates:
            raise SwissPairingError(
                "No player is eligible for the required full-point bye under Rule 28L3."
            )
        bye_candidates = list(candidates)
        preferred_bye = candidates[0]
    else:
        bye_candidates = [None]
        preferred_bye = None

    selected_bye: SwissPlayerState | None = None
    selected: tuple[
        _Cost,
        tuple[_Match, ...],
        SearchMode,
        bool,
        dict[int, int],
    ] | None = None
    paired_players: tuple[SwissPlayerState, ...] = ()
    for bye_candidate in bye_candidates:
        remaining = tuple(
            player
            for player in eligible
            if bye_candidate is None or player.player_id != bye_candidate.player_id
        )
        result = _solve_players(remaining, request.settings)
        if result is not None:
            selected_bye = bye_candidate
            selected = result
            paired_players = remaining
            break
    if selected is None:
        raise SwissPairingError(
            "No complete pairing satisfies the configured repeat and restricted-pair constraints."
        )

    cost, matches, search_mode, repeats_used, baseline_mates = selected
    context = _build_context(paired_players, request.settings)
    ordered_matches = sorted(
        matches,
        key=lambda match: (
            min(context.rank_index[match[0]], context.rank_index[match[1]]),
            max(context.rank_index[match[0]], context.rank_index[match[1]]),
        ),
    )
    games = tuple(
        SwissProposedGame(
            board_number=board_number,
            white_player_id=(left_id if left_color == "white" else right_id),
            black_player_id=(right_id if right_color == "black" else left_id),
            white_due_color=due_color(
                context.players[left_id if left_color == "white" else right_id]
            ),
            black_due_color=due_color(
                context.players[right_id if right_color == "black" else left_id]
            ),
            white_score=context.players[
                left_id if left_color == "white" else right_id
            ].score,
            black_score=context.players[
                right_id if right_color == "black" else left_id
            ].score,
            score_difference=abs(
                context.players[left_id].score - context.players[right_id].score
            ),
            is_floater_pairing=(
                context.players[left_id].score != context.players[right_id].score
            ),
            explanation=_pairing_explanation(
                context.players[left_id],
                context.players[right_id],
            ),
        )
        for board_number, (left_id, right_id, left_color, right_color) in enumerate(
            ordered_matches, start=1
        )
    )
    diagnostics = _diagnostics(
        request,
        paired_players,
        matches,
        bye_player=selected_bye,
        preferred_bye=preferred_bye,
        search_mode=search_mode,
        repeats_used=repeats_used,
        baseline_mates=baseline_mates,
    )
    return SwissPairingPlan(
        tournament_id=request.tournament_id,
        round_number=request.round_number,
        games=games,
        full_point_bye_player_id=(
            selected_bye.player_id if selected_bye is not None else None
        ),
        diagnostics=tuple(diagnostics),
        search_mode=search_mode,
        pairing_policy=request.settings.pairing_policy,
        cost=cost,
    )


__all__ = [
    "SwissPairingDiagnostic",
    "SwissPairingError",
    "SwissPairingPlan",
    "PairingPolicy",
    "SwissPairingRequest",
    "SwissPairingSettings",
    "SwissPlayerState",
    "SwissProposedGame",
    "due_color",
    "generate_swiss_pairings",
]
