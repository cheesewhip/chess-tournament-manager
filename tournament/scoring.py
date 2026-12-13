"""Pure score calculation and display ordering."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .models import ByeRecord, PairingRecord, Player, RoundResultEntry, Standing


@dataclass
class _MutableStanding:
    points: float = 0.0
    games_played: int = 0
    wins: int = 0
    draws: int = 0
    losses: int = 0
    bye_points: float = 0.0


def game_points(result: str) -> tuple[float, float] | None:
    if result == "pending":
        return None
    if result == "white_win":
        return (1.0, 0.0)
    if result == "draw":
        return (0.5, 0.5)
    if result == "black_win":
        return (0.0, 1.0)
    raise ValueError(f"Unknown game result: {result}")


def calculate_standings(
    players: Sequence[Player],
    pairings: Iterable[PairingRecord],
    byes: Iterable[ByeRecord],
    *,
    through_round: int,
) -> list[Standing]:
    pairing_list = list(pairings)
    bye_list = list(byes)
    assigned_ids = {
        player_id
        for pairing in pairing_list
        if pairing.round_number <= through_round
        for player_id in (pairing.white_player_id, pairing.black_player_id)
    } | {
        bye.player_id for bye in bye_list if bye.round_number <= through_round
    }
    included_ids = {
        player.id for player in players if player.active or player.id in assigned_ids
    }
    scores = {player_id: _MutableStanding() for player_id in included_ids}

    for pairing in pairing_list:
        if pairing.round_number > through_round:
            continue
        points = game_points(pairing.result)
        if points is None:
            continue
        white_score, black_score = points
        for player_id, score in (
            (pairing.white_player_id, white_score),
            (pairing.black_player_id, black_score),
        ):
            if player_id not in scores:
                continue
            row = scores[player_id]
            row.points += score
            if pairing.result_type == "played" or pairing.played_before_forfeit:
                row.games_played += 1
                if score == 1.0:
                    row.wins += 1
                elif score == 0.5:
                    row.draws += 1
                else:
                    row.losses += 1

    for bye in bye_list:
        if bye.round_number > through_round or bye.player_id not in scores:
            continue
        scores[bye.player_id].points += bye.points
        scores[bye.player_id].bye_points += bye.points

    standings = [
        Standing(
            player_id=player.id,
            name=player.name,
            rating=player.rating,
            is_unrated=player.is_unrated,
            points=scores[player.id].points,
            games_played=scores[player.id].games_played,
            wins=scores[player.id].wins,
            draws=scores[player.id].draws,
            losses=scores[player.id].losses,
            bye_points=scores[player.id].bye_points,
            active=player.active,
        )
        for player in players
        if player.id in included_ids
    ]

    # This is a stable display order, not a US Chess tiebreak calculation.
    standings.sort(
        key=lambda row: (
            -row.points,
            row.is_unrated,
            -(row.rating if row.rating is not None else -1),
            row.name.casefold(),
            row.player_id,
        )
    )
    return standings


def build_round_result_entries(
    players: Sequence[Player],
    pairings: Iterable[PairingRecord],
    byes: Iterable[ByeRecord],
    *,
    opponent_ranks: dict[int, int],
    through_round: int,
) -> list[RoundResultEntry]:
    """Build result cells using opponents' ranks in the displayed standings."""

    pairing_list = list(pairings)
    bye_list = list(byes)
    entries: list[RoundResultEntry] = []
    assigned_ids = {
        player_id
        for pairing in pairing_list
        if pairing.round_number <= through_round
        for player_id in (pairing.white_player_id, pairing.black_player_id)
    } | {
        bye.player_id for bye in bye_list if bye.round_number <= through_round
    }
    visible_ids = {
        player.id for player in players if player.active or player.id in assigned_ids
    }

    for pairing in pairing_list:
        if pairing.round_number > through_round:
            continue
        white_opponent_rank = opponent_ranks.get(
            pairing.black_player_id, pairing.black_player_id
        )
        black_opponent_rank = opponent_ranks.get(
            pairing.white_player_id, pairing.white_player_id
        )
        if pairing.result == "pending":
            white_code = black_code = "P"
            white_description = black_description = "Result pending"
        elif pairing.result_type == "forfeit" and not pairing.played_before_forfeit:
            if pairing.result == "white_win":
                white_code, black_code = "X", "F"
            elif pairing.result == "black_win":
                white_code, black_code = "F", "X"
            else:
                white_code = black_code = "Z"
            white_description = black_description = "Unplayed forfeit result"
        elif pairing.result == "white_win":
            white_code, black_code = "W", "L"
            white_description, black_description = (
                ("Forfeit win after play began", "Forfeit loss after play began")
                if pairing.played_before_forfeit
                else ("Win", "Loss")
            )
        elif pairing.result == "black_win":
            white_code, black_code = "L", "W"
            white_description, black_description = (
                ("Forfeit loss after play began", "Forfeit win after play began")
                if pairing.played_before_forfeit
                else ("Loss", "Win")
            )
        else:
            white_code = black_code = "D"
            white_description = black_description = (
                "Forfeit draw after play began"
                if pairing.played_before_forfeit
                else "Draw"
            )

        for player_id, code, opponent_rank, description in (
            (
                pairing.white_player_id,
                white_code,
                white_opponent_rank,
                white_description,
            ),
            (
                pairing.black_player_id,
                black_code,
                black_opponent_rank,
                black_description,
            ),
        ):
            if player_id in visible_ids:
                entries.append(
                    RoundResultEntry(
                        player_id=player_id,
                        round_number=pairing.round_number,
                        code=f"{code} {opponent_rank}",
                        description=(
                            f"{description} against current rank {opponent_rank}"
                        ),
                    )
                )

    for bye in bye_list:
        if bye.round_number > through_round or bye.player_id not in visible_ids:
            continue
        if bye.kind == "automatic_full":
            code = "B"
            description = "Pairing-allocated full-point bye"
        elif bye.points == 0.5:
            code = "H"
            description = "Requested half-point bye"
        else:
            code = "U"
            description = "Requested zero-point bye (unpaired)"
        entries.append(
            RoundResultEntry(
                player_id=bye.player_id,
                round_number=bye.round_number,
                code=code,
                description=description,
            )
        )

    return entries

