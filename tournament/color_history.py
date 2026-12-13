"""Pure color-history derivation and verification from authoritative records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Literal, Sequence

from .models import ByeRecord, Color, PairingRecord, Player, RoundRecord


ColorEntryKind = Literal[
    "played",
    "played_forfeit",
    "pending",
    "unplayed_forfeit",
    "half_point_bye",
    "zero_point_bye",
    "full_point_bye",
    "unassigned",
]


@dataclass(frozen=True)
class ColorRoundEntry:
    round_number: int
    marker: str
    kind: ColorEntryKind
    assigned_color: Color | None
    counts_for_color: bool
    opponent_player_id: int | None
    opponent_pairing_number: int | None
    opponent_name: str | None
    result_label: str
    round_status: str | None


@dataclass(frozen=True)
class ColorDiagnostic:
    code: str
    message: str
    round_number: int | None = None


@dataclass(frozen=True)
class PlayerColorHistory:
    player_id: int
    player_name: str
    pairing_number: int
    active: bool
    white_games: int
    black_games: int
    color_difference: int
    due_color: Color | None
    consecutive_color: Color | None
    consecutive_count: int
    projected_white_games: int
    projected_black_games: int
    entries: tuple[ColorRoundEntry, ...]
    diagnostics: tuple[ColorDiagnostic, ...]

    @property
    def history_label(self) -> str:
        return "-".join(entry.marker for entry in self.entries) or "—"


def due_color_from_history(
    color_history: Iterable[Color | None],
) -> Color | None:
    """Apply Rules 29E3a/29E4: equalize first, otherwise alternate."""

    played = tuple(color for color in color_history if color is not None)
    if not played:
        return None
    whites = played.count("white")
    blacks = played.count("black")
    if whites > blacks:
        return "black"
    if blacks > whites:
        return "white"
    return "black" if played[-1] == "white" else "white"


def _streak(colors: Sequence[Color]) -> tuple[Color | None, int]:
    if not colors:
        return None, 0
    latest = colors[-1]
    count = 0
    for color in reversed(colors):
        if color != latest:
            break
        count += 1
    return latest, count


def _result_label(pairing: PairingRecord, *, player_is_white: bool) -> str:
    if pairing.result == "pending":
        return "Pending"
    if pairing.result == "draw":
        outcome = "Draw"
    else:
        won = (pairing.result == "white_win") == player_is_white
        outcome = "Win" if won else "Loss"
    if pairing.result_type == "forfeit":
        qualifier = (
            "forfeit after play began"
            if pairing.played_before_forfeit
            else "unplayed forfeit"
        )
        return f"{outcome} · {qualifier}"
    return outcome


def _bye_entry(bye: ByeRecord, round_status: str | None) -> ColorRoundEntry:
    if bye.kind == "automatic_full":
        marker, kind, label = "FB", "full_point_bye", "Full-point bye"
    elif bye.points == 0.5:
        marker, kind, label = "H", "half_point_bye", "Half-point bye"
    else:
        marker, kind, label = "U", "zero_point_bye", "Zero-point bye"
    return ColorRoundEntry(
        round_number=bye.round_number,
        marker=marker,
        kind=kind,
        assigned_color=None,
        counts_for_color=False,
        opponent_player_id=None,
        opponent_pairing_number=None,
        opponent_name=None,
        result_label=label,
        round_status=round_status,
    )


def _game_entry(
    pairing: PairingRecord,
    player_id: int,
    players_by_id: dict[int, Player],
    pairing_numbers: dict[int, int],
    round_status: str | None,
) -> ColorRoundEntry:
    player_is_white = pairing.white_player_id == player_id
    assigned_color: Color = "white" if player_is_white else "black"
    opponent_id = (
        pairing.black_player_id if player_is_white else pairing.white_player_id
    )
    opponent = players_by_id[opponent_id]
    if pairing.result == "pending":
        marker = "W*" if player_is_white else "B*"
        kind: ColorEntryKind = "pending"
        counts = False
    elif pairing.result_type == "forfeit" and not pairing.played_before_forfeit:
        marker = "F(W)" if player_is_white else "F(B)"
        kind = "unplayed_forfeit"
        counts = False
    else:
        marker = "W" if player_is_white else "B"
        kind = (
            "played_forfeit"
            if pairing.played_before_forfeit
            else "played"
        )
        counts = True
    return ColorRoundEntry(
        round_number=pairing.round_number,
        marker=marker,
        kind=kind,
        assigned_color=assigned_color,
        counts_for_color=counts,
        opponent_player_id=opponent_id,
        opponent_pairing_number=pairing_numbers.get(opponent_id),
        opponent_name=opponent.name,
        result_label=_result_label(pairing, player_is_white=player_is_white),
        round_status=round_status,
    )


def build_color_histories(
    players: Sequence[Player],
    pairings: Iterable[PairingRecord],
    byes: Iterable[ByeRecord],
    rounds: Iterable[RoundRecord],
    *,
    pairing_numbers: dict[int, int],
    through_round: int,
) -> tuple[PlayerColorHistory, ...]:
    """Derive actual/projected color histories without persisted counters."""

    player_list = list(players)
    players_by_id = {player.id: player for player in player_list}
    pairing_list = [
        pairing for pairing in pairings if pairing.round_number <= through_round
    ]
    bye_list = [bye for bye in byes if bye.round_number <= through_round]
    round_statuses = {
        round_record.round_number: round_record.status
        for round_record in rounds
        if round_record.round_number <= through_round
    }
    games_by_player_round: dict[tuple[int, int], PairingRecord] = {}
    for pairing in pairing_list:
        games_by_player_round[(pairing.white_player_id, pairing.round_number)] = pairing
        games_by_player_round[(pairing.black_player_id, pairing.round_number)] = pairing
    byes_by_player_round = {
        (bye.player_id, bye.round_number): bye for bye in bye_list
    }

    histories: list[PlayerColorHistory] = []
    for player in sorted(
        player_list,
        key=lambda item: (pairing_numbers.get(item.id, item.registration_order), item.id),
    ):
        entries: list[ColorRoundEntry] = []
        for round_number in range(1, through_round + 1):
            game = games_by_player_round.get((player.id, round_number))
            if game is not None:
                entries.append(
                    _game_entry(
                        game,
                        player.id,
                        players_by_id,
                        pairing_numbers,
                        round_statuses.get(round_number),
                    )
                )
                continue
            bye = byes_by_player_round.get((player.id, round_number))
            if bye is not None:
                entries.append(_bye_entry(bye, round_statuses.get(round_number)))
                continue
            entries.append(
                ColorRoundEntry(
                    round_number=round_number,
                    marker="—",
                    kind="unassigned",
                    assigned_color=None,
                    counts_for_color=False,
                    opponent_player_id=None,
                    opponent_pairing_number=None,
                    opponent_name=None,
                    result_label="No assignment",
                    round_status=round_statuses.get(round_number),
                )
            )

        actual_colors = [
            entry.assigned_color
            for entry in entries
            if entry.counts_for_color and entry.assigned_color is not None
        ]
        projected_colors = [
            entry.assigned_color
            for entry in entries
            if (entry.counts_for_color or entry.kind == "pending")
            and entry.assigned_color is not None
        ]
        white_games = actual_colors.count("white")
        black_games = actual_colors.count("black")
        consecutive_color, consecutive_count = _streak(actual_colors)
        diagnostics: list[ColorDiagnostic] = []

        if abs(white_games - black_games) >= 2:
            diagnostics.append(
                ColorDiagnostic(
                    "color_imbalance",
                    "Actual White/Black difference is two or more; review Rule 27A4 and Rule 29E4 exceptions.",
                )
            )
        run_color: Color | None = None
        run_count = 0
        for entry in entries:
            if not entry.counts_for_color or entry.assigned_color is None:
                continue
            if entry.assigned_color == run_color:
                run_count += 1
            else:
                run_color = entry.assigned_color
                run_count = 1
            if run_count == 3:
                diagnostics.append(
                    ColorDiagnostic(
                        "three_color_streak",
                        f"Rounds through {entry.round_number} contain three consecutive played games as {run_color.title()}; review Rule 27A4 and applicable exceptions.",
                        entry.round_number,
                    )
                )

        for entry in entries:
            if (
                entry.assigned_color is None
                or not (entry.counts_for_color or entry.kind == "pending")
            ):
                continue
            prior_actual = [
                prior.assigned_color
                for prior in entries
                if prior.round_number < entry.round_number
                and prior.counts_for_color
                and prior.assigned_color is not None
            ]
            due = due_color_from_history(prior_actual)
            if due is not None and entry.assigned_color != due:
                action = "assigns" if entry.kind == "pending" else "was played as"
                diagnostics.append(
                    ColorDiagnostic(
                        "opposite_due_color",
                        f"Round {entry.round_number} {action} {entry.assigned_color.title()} while {due.title()} is due under Rules 29E3a/29E4; pairing exceptions may apply.",
                        entry.round_number,
                    )
                )
            if entry.kind == "pending":
                projected_streak_color, projected_streak_count = _streak(
                    prior_actual + [entry.assigned_color]
                )
            else:
                projected_streak_color, projected_streak_count = None, 0
            if entry.kind == "pending" and projected_streak_count >= 3:
                diagnostics.append(
                    ColorDiagnostic(
                        "projected_three_color_streak",
                        f"Round {entry.round_number} would create three consecutive {projected_streak_color.title()} assignments if played; review Rule 27A4 exceptions.",
                        entry.round_number,
                    )
                )

        source_actual = [
            "white"
            if pairing.white_player_id == player.id
            else "black"
            for pairing in sorted(
                (
                    game
                    for game in pairing_list
                    if player.id in (game.white_player_id, game.black_player_id)
                    and game.result != "pending"
                    and (
                        game.result_type == "played"
                        or game.played_before_forfeit
                    )
                ),
                key=lambda game: (game.round_number, game.board_number, game.id),
            )
        ]
        if source_actual != actual_colors:
            diagnostics.append(
                ColorDiagnostic(
                    "source_history_mismatch",
                    "Displayed color history does not match the authoritative game records.",
                )
            )

        histories.append(
            PlayerColorHistory(
                player_id=player.id,
                player_name=player.name,
                pairing_number=pairing_numbers.get(
                    player.id, player.registration_order
                ),
                active=player.active,
                white_games=white_games,
                black_games=black_games,
                color_difference=white_games - black_games,
                due_color=due_color_from_history(actual_colors),
                consecutive_color=consecutive_color,
                consecutive_count=consecutive_count,
                projected_white_games=projected_colors.count("white"),
                projected_black_games=projected_colors.count("black"),
                entries=tuple(entries),
                diagnostics=tuple(diagnostics),
            )
        )
    return tuple(histories)


__all__ = [
    "ColorDiagnostic",
    "ColorRoundEntry",
    "PlayerColorHistory",
    "build_color_histories",
    "due_color_from_history",
]
