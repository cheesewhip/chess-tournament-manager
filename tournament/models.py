from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


Color = Literal["white", "black"]
PairingPolicy = Literal["score_first"]
TournamentStatus = Literal["setup", "in_progress", "completed"]
GameResult = Literal["pending", "white_win", "draw", "black_win"]
ByeKind = Literal["manual", "automatic_full"]
ResultType = Literal["played", "forfeit"]
RoundStatus = Literal["paired", "in_progress", "completed", "reopened"]


@dataclass(frozen=True)
class Tournament:
    id: int
    name: str
    number_of_rounds: int
    first_board_top_color: Color
    current_round: int
    half_point_bye_limit: int = 1
    half_point_bye_rounds: tuple[int, ...] = ()
    bye_request_deadline: str | None = None
    irrevocable_bye_rounds: tuple[int, ...] = ()
    pairing_policy: PairingPolicy = "score_first"
    status: TournamentStatus = "setup"
    completed_at: str | None = None
    final_standings_needs_review: bool = False


@dataclass(frozen=True)
class Player:
    id: int
    tournament_id: int
    name: str
    rating: int | None
    us_chess_id: str | None
    is_unrated: bool
    registration_order: int
    active: bool = True

    @property
    def rating_label(self) -> str:
        return "UR" if self.is_unrated else str(self.rating)


@dataclass(frozen=True)
class PlayerInput:
    name: str
    rating: int | None
    us_chess_id: str | None
    is_unrated: bool


@dataclass(frozen=True)
class PlayerUpdate:
    id: int
    name: str
    rating: int | None
    us_chess_id: str | None
    is_unrated: bool
    active: bool


@dataclass(frozen=True)
class PairingGame:
    board_number: int
    white_player_id: int
    black_player_id: int
    top_seed_player_id: int


@dataclass(frozen=True)
class RoundOnePlan:
    ranked_player_ids: tuple[int, ...]
    games: tuple[PairingGame, ...]
    automatic_bye_player_id: int | None


@dataclass(frozen=True)
class PairingRecord:
    id: int
    tournament_id: int
    round_number: int
    board_number: int
    white_player_id: int
    black_player_id: int
    result: GameResult
    result_type: ResultType = "played"
    original_result: GameResult | None = None
    original_result_type: ResultType | None = None
    played_before_forfeit: bool = False
    original_played_before_forfeit: bool | None = None


@dataclass(frozen=True)
class ByeRecord:
    id: int
    tournament_id: int
    player_id: int
    round_number: int
    points: float
    kind: ByeKind
    requested_at: str | None = None
    irrevocable: bool = False


@dataclass(frozen=True)
class RoundRecord:
    tournament_id: int
    round_number: int
    status: RoundStatus
    pairings_stale: bool = False
    stale_reason: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    reopened_at: str | None = None


@dataclass(frozen=True)
class AuditRecord:
    id: int
    tournament_id: int
    entity_type: str
    entity_id: int | None
    round_number: int | None
    action: str
    old_value: str | None
    new_value: str | None
    reason: str | None
    created_at: str
    undone_at: str | None = None
    undo_of_id: int | None = None


@dataclass(frozen=True)
class CorrectionImpact:
    stale_rounds: tuple[int, ...] = ()
    protected_rounds: tuple[int, ...] = ()

    @property
    def has_downstream_impact(self) -> bool:
        return bool(self.stale_rounds or self.protected_rounds)


@dataclass(frozen=True)
class TournamentResetSummary:
    mode: Literal["restart", "full_reset"]
    rounds_removed: int
    pairings_removed: int
    byes_removed: int
    players_removed: int
    backup_path: str


@dataclass(frozen=True)
class RoundResultEntry:
    player_id: int
    round_number: int
    code: str
    description: str


@dataclass(frozen=True)
class Standing:
    player_id: int
    name: str
    rating: int | None
    is_unrated: bool
    points: float
    games_played: int
    wins: int
    draws: int
    losses: int
    bye_points: float
    active: bool = True

    @property
    def rating_label(self) -> str:
        return "UR" if self.is_unrated else str(self.rating)

