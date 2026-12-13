from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone

from .color_history import PlayerColorHistory, build_color_histories
from .database import Repository, RepositoryError
from .models import (
    AuditRecord,
    ByeRecord,
    CorrectionImpact,
    PairingGame,
    PairingRecord,
    Player,
    PlayerInput,
    PlayerUpdate,
    RoundOnePlan,
    RoundRecord,
    RoundResultEntry,
    Standing,
    Tournament,
    TournamentResetSummary,
)
from .pairing import (
    ShuffleSource,
    make_first_round_pairings_from_ranked,
    rank_first_round_players,
)
from .scoring import build_round_result_entries, calculate_standings
from .swiss import (
    SwissPairingError,
    SwissPairingPlan,
    SwissPairingRequest,
    SwissPairingSettings,
    SwissPlayerState,
    generate_swiss_pairings,
)
from .validation import (
    ValidationError,
    parse_players_csv,
    validate_pairing_policy,
    validate_player_input,
    validate_tournament_settings,
)


class TournamentError(RuntimeError):
    pass


RESULT_SPECS = {
    "pending": ("pending", "played", False),
    "white_win": ("white_win", "played", False),
    "draw": ("draw", "played", False),
    "black_win": ("black_win", "played", False),
    "white_forfeit_win": ("white_win", "forfeit", False),
    "black_forfeit_win": ("black_win", "forfeit", False),
    "forfeit_draw": ("draw", "forfeit", False),
    "white_played_forfeit_win": ("white_win", "forfeit", True),
    "black_played_forfeit_win": ("black_win", "forfeit", True),
    "played_forfeit_draw": ("draw", "forfeit", True),
}


def _same_registration(left, right) -> bool:
    left_id = (left.us_chess_id or "").casefold()
    right_id = (right.us_chess_id or "").casefold()
    if left_id and left_id == right_id:
        return True
    return (
        left.name.casefold() == right.name.casefold()
        and left.rating == right.rating
        and left.is_unrated == right.is_unrated
    )


def _reject_duplicate_registrations(candidates, existing=()) -> None:
    accepted = list(existing)
    for candidate in candidates:
        duplicate = next(
            (player for player in accepted if _same_registration(candidate, player)),
            None,
        )
        if duplicate is not None:
            if (
                candidate.us_chess_id
                and duplicate.us_chess_id
                and candidate.us_chess_id.casefold()
                == duplicate.us_chess_id.casefold()
            ):
                raise ValidationError(
                    f"US Chess ID {candidate.us_chess_id} is already registered; "
                    "US Chess IDs must be unique."
                )
            raise ValidationError(
                f"{candidate.name} appears to already be registered."
            )
        accepted.append(candidate)


def _parse_deadline(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValidationError("Bye request deadline must be an ISO date and time.") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _deadline_has_passed(
    tournament: Tournament, *, now: datetime | None = None
) -> bool:
    deadline = _parse_deadline(tournament.bye_request_deadline)
    if deadline is None:
        return False
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc) > deadline.astimezone(timezone.utc)


class TournamentService:
    def __init__(self, repository: Repository):
        self.repository = repository

    def _tournament(self, tournament_id: int) -> Tournament:
        tournament = self.repository.get_tournament(tournament_id)
        if tournament is None:
            raise TournamentError("Tournament not found.")
        return tournament

    def _editable_tournament(self, tournament_id: int) -> Tournament:
        tournament = self._tournament(tournament_id)
        if tournament.status == "completed":
            raise TournamentError(
                "Tournament is completed and read-only. Reopen the tournament "
                "before changing players, byes, pairings, rounds, or results."
            )
        return tournament

    def get_tournament(self, tournament_id: int) -> Tournament:
        return self._tournament(tournament_id)

    def tournaments(self) -> Sequence[Tournament]:
        return self.repository.list_tournaments()

    def create_tournament(
        self,
        name: str,
        number_of_rounds: int,
        first_board_top_color: str = "white",
        pairing_policy: str = "score_first",
    ) -> Tournament:
        settings = validate_tournament_settings(
            name, number_of_rounds, first_board_top_color
        )
        return self.repository.create_tournament(
            *settings,
            pairing_policy=validate_pairing_policy(pairing_policy),
        )

    def update_tournament(
        self,
        tournament_id: int,
        *,
        name: str,
        number_of_rounds: int,
        first_board_top_color: str,
        pairing_policy: str | None = None,
    ) -> Tournament:
        tournament = self._editable_tournament(tournament_id)
        settings = validate_tournament_settings(
            name, number_of_rounds, first_board_top_color
        )
        normalized_pairing_policy = validate_pairing_policy(
            tournament.pairing_policy
            if pairing_policy is None
            else pairing_policy
        )
        latest_bye_round = max(
            (bye.round_number for bye in self.repository.list_byes(tournament_id)),
            default=0,
        )
        required_rounds = max(tournament.current_round, latest_bye_round)
        if number_of_rounds < required_rounds:
            raise ValidationError(
                f"Number of rounds cannot be below round {required_rounds}, which already has data."
            )
        if (
            tournament.current_round > 0
            and first_board_top_color != tournament.first_board_top_color
        ):
            raise TournamentError(
                "First-board color is locked after round 1 has been generated."
            )
        try:
            return self.repository.update_tournament(
                tournament_id,
                name=settings[0],
                number_of_rounds=settings[1],
                first_board_top_color=settings[2],
                pairing_policy=normalized_pairing_policy,
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def update_bye_policy(
        self,
        tournament_id: int,
        *,
        half_point_bye_limit: int,
        half_point_bye_rounds: Sequence[int],
        bye_request_deadline: str | None,
        irrevocable_bye_rounds: Sequence[int],
    ) -> Tournament:
        tournament = self._editable_tournament(tournament_id)
        if (
            isinstance(half_point_bye_limit, bool)
            or not isinstance(half_point_bye_limit, int)
            or not 0 <= half_point_bye_limit <= tournament.number_of_rounds
        ):
            raise ValidationError(
                f"Half-point bye limit must be between 0 and {tournament.number_of_rounds}."
            )
        allowed = tuple(sorted(set(half_point_bye_rounds)))
        irrevocable = tuple(sorted(set(irrevocable_bye_rounds)))
        if any(
            isinstance(round_number, bool)
            or not isinstance(round_number, int)
            or not 1 <= round_number <= tournament.number_of_rounds
            for round_number in (*allowed, *irrevocable)
        ):
            raise ValidationError(
                f"Bye policy rounds must be between 1 and {tournament.number_of_rounds}."
            )
        if not set(irrevocable).issubset(allowed):
            raise ValidationError(
                "Irrevocable bye rounds must also permit half-point byes."
            )
        deadline = None
        if bye_request_deadline:
            deadline = _parse_deadline(bye_request_deadline).isoformat()

        half_byes = [
            bye
            for bye in self.repository.list_byes(tournament_id)
            if bye.kind == "manual" and bye.points == 0.5
        ]
        counts: dict[int, int] = {}
        for bye in half_byes:
            counts[bye.player_id] = counts.get(bye.player_id, 0) + 1
            if bye.round_number not in allowed:
                raise TournamentError(
                    f"Round {bye.round_number} already has a half-point bye; "
                    "cancel or correct it before disabling that round."
                )
        if any(count > half_point_bye_limit for count in counts.values()):
            raise TournamentError(
                "Existing half-point bye requests exceed the proposed limit."
            )
        try:
            return self.repository.update_bye_policy(
                tournament_id,
                half_point_bye_limit=half_point_bye_limit,
                half_point_bye_rounds=allowed,
                bye_request_deadline=deadline,
                irrevocable_bye_rounds=irrevocable,
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def reset_tournament(
        self,
        tournament_id: int,
        *,
        mode: str,
        confirmation_name: str,
        confirmed: bool,
        reactivate_players: bool = True,
    ) -> TournamentResetSummary:
        tournament = self._tournament(tournament_id)
        if mode not in {"restart", "full_reset"}:
            raise ValidationError("Choose Restart tournament or Full reset.")
        if not confirmed:
            raise ValidationError(
                "Confirm that you understand the active tournament data will be "
                "reset after a backup is created."
            )
        if confirmation_name.strip() != tournament.name:
            raise ValidationError(
                f'Type the tournament name exactly: "{tournament.name}".'
            )
        try:
            return self.repository.reset_tournament(
                tournament_id,
                clear_players=mode == "full_reset",
                reactivate_players=reactivate_players,
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def tournament_completion_issues(self, tournament_id: int) -> tuple[str, ...]:
        """Return every currently known blocker to finalizing an event."""

        tournament = self._tournament(tournament_id)
        if tournament.status == "completed":
            return ()
        issues: list[str] = []
        players = self.repository.list_players(tournament_id, active_only=False)
        if not players:
            issues.append("No players are registered.")
        if tournament.current_round < tournament.number_of_rounds:
            issues.append(
                f"Final round not reached: round {tournament.current_round} of "
                f"{tournament.number_of_rounds} is current."
            )

        rounds = {
            record.round_number: record
            for record in self.repository.list_rounds(tournament_id)
        }
        for round_number in range(1, tournament.number_of_rounds + 1):
            record = rounds.get(round_number)
            if record is None:
                issues.append(f"Round {round_number} has not been generated.")
                continue
            if record.status != "completed":
                issues.append(
                    f"Round {round_number} is {record.status.replace('_', ' ')}; "
                    "it must be completed."
                )
            if record.pairings_stale:
                issues.append(
                    f"Round {round_number} has unresolved pairing-review warnings."
                )

        pairings = self.repository.list_pairings(tournament_id)
        pending = [pairing for pairing in pairings if pairing.result == "pending"]
        if pending:
            issues.append(
                f"{len(pending)} game result(s) are still pending."
            )

        assignments: set[tuple[int, int]] = set()
        for pairing in pairings:
            for player_id in (
                pairing.white_player_id,
                pairing.black_player_id,
            ):
                key = (pairing.round_number, player_id)
                if key in assignments:
                    issues.append(
                        f"Player {player_id} has conflicting assignments in "
                        f"round {pairing.round_number}."
                    )
                assignments.add(key)
        for bye in self.repository.list_byes(tournament_id):
            key = (bye.round_number, bye.player_id)
            if key in assignments:
                issues.append(
                    f"Player {bye.player_id} has both a game and a bye in "
                    f"round {bye.round_number}."
                )
            assignments.add(key)
            valid_bye = (
                bye.kind == "manual" and bye.points in {0.0, 0.5}
            ) or (
                bye.kind == "automatic_full" and bye.points == 1.0
            )
            if not valid_bye:
                issues.append(
                    f"Bye {bye.id} has an unresolved type or point value."
                )

        try:
            standings = self.standings(
                tournament_id, through_round=tournament.number_of_rounds
            )
            if players and len(standings) != len(players):
                issues.append("Final standings do not include every registered player.")
            histories = self.color_histories(
                tournament_id, through_round=tournament.number_of_rounds
            )
            if any(
                diagnostic.code == "source_history_mismatch"
                for history in histories
                for diagnostic in history.diagnostics
            ):
                issues.append(
                    "Color history does not match the authoritative game records."
                )
        except (TournamentError, ValidationError, ValueError) as error:
            issues.append(f"Final standings could not be calculated: {error}")

        return tuple(dict.fromkeys(issues))

    def complete_tournament(
        self, tournament_id: int, *, confirmed: bool
    ) -> Tournament:
        tournament = self._tournament(tournament_id)
        if tournament.status == "completed":
            raise TournamentError("Tournament is already completed.")
        if not confirmed:
            raise ValidationError(
                "Confirm that the final standings have been reviewed."
            )
        issues = self.tournament_completion_issues(tournament_id)
        if issues:
            raise TournamentError(
                "Tournament cannot be completed: " + " ".join(issues)
            )

        standings = self.standings(
            tournament_id, through_round=tournament.number_of_rounds
        )
        pairing_numbers = self.repository.pairing_numbers(tournament_id)
        round_entries = self.round_result_entries(
            tournament_id, through_round=tournament.number_of_rounds
        )
        codes_by_player: dict[int, list[str]] = {}
        for entry in round_entries:
            codes_by_player.setdefault(entry.player_id, []).append(entry.code)
        final_snapshot = [
            {
                "rank": rank,
                "player_id": standing.player_id,
                "pairing_number": pairing_numbers[standing.player_id],
                "name": standing.name,
                "score": standing.points,
                "round_results": codes_by_player.get(standing.player_id, []),
            }
            for rank, standing in enumerate(standings, start=1)
        ]
        try:
            return self.repository.complete_tournament(
                tournament_id, final_standings=final_snapshot
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def reopen_tournament(
        self,
        tournament_id: int,
        *,
        confirmed: bool,
        reason: str,
    ) -> Tournament:
        tournament = self._tournament(tournament_id)
        if tournament.status != "completed":
            raise TournamentError("Only a completed tournament can be reopened.")
        if not confirmed:
            raise ValidationError("Confirm reopening the completed tournament.")
        if not reason.strip():
            raise ValidationError("Enter a reason for reopening the tournament.")
        try:
            return self.repository.reopen_tournament(
                tournament_id, reason=reason.strip()
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def register_player(self, tournament_id: int, player: PlayerInput) -> Player:
        tournament = self._editable_tournament(tournament_id)
        if tournament.current_round > 0:
            raise TournamentError(
                "Roster changes after round 1 require late-entry rules, which are not implemented yet."
            )
        normalized = validate_player_input(player)
        _reject_duplicate_registrations(
            [normalized],
            self.repository.list_players(tournament_id, active_only=False),
        )
        try:
            return self.repository.add_players(tournament_id, [normalized])[0]
        except sqlite3.IntegrityError as error:
            if normalized.us_chess_id:
                raise ValidationError(
                    f"US Chess ID {normalized.us_chess_id} is already registered."
                ) from error
            raise ValidationError("Player could not be registered.") from error

    def import_players_csv(
        self, tournament_id: int, content: bytes | str
    ) -> list[Player]:
        tournament = self._editable_tournament(tournament_id)
        if tournament.current_round > 0:
            raise TournamentError(
                "CSV import after round 1 requires late-entry rules, which are not implemented yet."
            )
        players = parse_players_csv(content)
        _reject_duplicate_registrations(
            players,
            self.repository.list_players(tournament_id, active_only=False),
        )
        try:
            return self.repository.add_players(tournament_id, players)
        except sqlite3.IntegrityError as error:
            raise ValidationError(
                "No players were imported because a US Chess ID is already registered."
            ) from error

    def remove_player(self, tournament_id: int, player_id: int) -> None:
        self.remove_players(tournament_id, [player_id])

    def remove_players(
        self, tournament_id: int, player_ids: Sequence[int]
    ) -> None:
        self._editable_tournament(tournament_id)
        if len(player_ids) != len(set(player_ids)):
            raise ValidationError("The player removal contains duplicate rows.")
        active_ids = {
            player.id for player in self.repository.list_players(tournament_id)
        }
        if any(player_id not in active_ids for player_id in player_ids):
            raise TournamentError(
                "One or more players are not active in this tournament."
            )
        try:
            self.repository.deactivate_players(tournament_id, player_ids)
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def update_players(
        self, tournament_id: int, updates: Sequence[PlayerUpdate]
    ) -> list[Player]:
        self._editable_tournament(tournament_id)

        existing = {
            player.id: player
            for player in self.repository.list_players(
                tournament_id, active_only=False
            )
        }
        update_ids = [update.id for update in updates]
        if len(update_ids) != len(set(update_ids)):
            raise ValidationError("The player update contains duplicate rows.")
        if any(player_id not in existing for player_id in update_ids):
            raise TournamentError("A player row does not belong to this tournament.")

        normalized: list[PlayerUpdate] = []
        for update in updates:
            if not isinstance(update.active, bool):
                raise ValidationError("Active status must be true or false.")
            player = validate_player_input(
                PlayerInput(
                    name=update.name,
                    rating=update.rating,
                    us_chess_id=update.us_chess_id,
                    is_unrated=update.is_unrated,
                )
            )
            normalized.append(
                PlayerUpdate(
                    id=update.id,
                    name=player.name,
                    rating=player.rating,
                    us_chess_id=player.us_chess_id,
                    is_unrated=player.is_unrated,
                    active=update.active,
                )
            )

        updates_by_id = {update.id: update for update in normalized}
        prospective_players = [
            updates_by_id.get(player.id, player) for player in existing.values()
        ]
        _reject_duplicate_registrations(prospective_players)
        try:
            self.repository.update_players(tournament_id, normalized)
        except sqlite3.IntegrityError as error:
            raise ValidationError(
                "Player changes were not saved because a US Chess ID is duplicated."
            ) from error
        except RepositoryError as error:
            raise TournamentError(str(error)) from error
        return self.repository.list_players(tournament_id, active_only=False)

    def save_manual_bye(
        self,
        tournament_id: int,
        player_id: int,
        round_number: int,
        points: float,
        *,
        now: datetime | None = None,
    ) -> ByeRecord:
        tournament = self._editable_tournament(tournament_id)
        if isinstance(round_number, bool) or not isinstance(round_number, int):
            raise ValidationError("Bye round must be a whole number.")
        if not 1 <= round_number <= tournament.number_of_rounds:
            raise ValidationError(
                f"Bye round must be between 1 and {tournament.number_of_rounds}."
            )
        if points not in (0.0, 0.5):
            raise ValidationError("Manual byes may be zero or half a point.")
        active_ids = {
            player.id for player in self.repository.list_players(tournament_id)
        }
        if player_id not in active_ids:
            raise TournamentError("Player not found in this tournament.")
        if self.repository.round_exists(tournament_id, round_number):
            raise TournamentError(
                f"Round {round_number} is already generated; its byes are locked."
            )
        if self.repository.player_has_pairing(
            tournament_id, player_id, round_number
        ):
            raise TournamentError("That player already has a pairing in this round.")
        existing = next(
            (
                bye
                for bye in self.repository.list_byes(tournament_id, round_number)
                if bye.player_id == player_id
            ),
            None,
        )
        if existing is not None and existing.kind != "manual":
            raise TournamentError(
                "That player already has a pairing-allocated full-point bye."
            )
        if existing is not None and existing.irrevocable and existing.points != points:
            raise TournamentError(
                "This requested bye is irrevocable under the tournament policy."
            )
        if _deadline_has_passed(tournament, now=now):
            raise TournamentError("The tournament's bye request deadline has passed.")
        if points == 0.5:
            if round_number not in tournament.half_point_bye_rounds:
                raise TournamentError(
                    f"Tournament policy does not permit a half-point bye in round {round_number}."
                )
            used = sum(
                bye.kind == "manual"
                and bye.points == 0.5
                and bye.player_id == player_id
                and (existing is None or bye.id != existing.id)
                for bye in self.repository.list_byes(tournament_id)
            )
            if used >= tournament.half_point_bye_limit:
                raise TournamentError(
                    f"This tournament allows at most {tournament.half_point_bye_limit} "
                    "half-point bye request(s) per player."
                )
        irrevocable = (
            points == 0.5 and round_number in tournament.irrevocable_bye_rounds
        )
        try:
            return self.repository.upsert_manual_bye(
                tournament_id,
                player_id,
                round_number,
                float(points),
                irrevocable=irrevocable,
            )
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error

    def delete_manual_bye(
        self,
        tournament_id: int,
        bye_id: int,
        *,
        now: datetime | None = None,
    ) -> None:
        tournament = self._editable_tournament(tournament_id)
        bye = next(
            (
                item
                for item in self.repository.list_byes(tournament_id)
                if item.id == bye_id
            ),
            None,
        )
        if bye is None or bye.kind != "manual":
            raise TournamentError("Manual bye not found.")
        if bye.irrevocable:
            raise TournamentError(
                "This requested bye is irrevocable under the tournament policy."
            )
        if _deadline_has_passed(tournament, now=now):
            raise TournamentError("The tournament's bye request deadline has passed.")
        if self.repository.round_exists(tournament_id, bye.round_number):
            raise TournamentError(
                f"Round {bye.round_number} is already generated; its byes are locked."
            )
        try:
            self.repository.delete_manual_bye(tournament_id, bye_id)
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def correct_manual_bye(
        self,
        tournament_id: int,
        bye_id: int,
        *,
        points: float | None,
        reason: str,
    ) -> CorrectionImpact:
        tournament = self._editable_tournament(tournament_id)
        if not reason.strip():
            raise ValidationError("Enter a reason for the bye correction.")
        bye = next(
            (
                item
                for item in self.repository.list_byes(tournament_id)
                if item.id == bye_id
            ),
            None,
        )
        if bye is None or bye.kind != "manual":
            raise TournamentError("Requested bye not found.")
        round_record = self.repository.get_round(tournament_id, bye.round_number)
        if round_record is None:
            raise TournamentError(
                "Use the normal bye controls before pairings are generated."
            )
        if round_record.status == "completed":
            raise TournamentError(
                f"Reopen round {bye.round_number} before correcting its bye."
            )
        if round_record.status == "in_progress":
            raise TournamentError(
                "A bye cannot replace or alter assignments after the round has started."
            )
        if points is None:
            try:
                return self.repository.delete_manual_bye(
                    tournament_id,
                    bye_id,
                    reason=reason.strip(),
                    correction=True,
                )
            except RepositoryError as error:
                raise TournamentError(str(error)) from error
        if points not in (0.0, 0.5):
            raise ValidationError("Requested byes may be zero or half a point.")
        if points == 0.5:
            if bye.round_number not in tournament.half_point_bye_rounds:
                raise TournamentError(
                    f"Tournament policy does not permit a half-point bye in round {bye.round_number}."
                )
            used = sum(
                item.kind == "manual"
                and item.points == 0.5
                and item.player_id == bye.player_id
                and item.id != bye.id
                for item in self.repository.list_byes(tournament_id)
            )
            if used >= tournament.half_point_bye_limit:
                raise TournamentError("The player's half-point bye limit is already reached.")
        try:
            self.repository.upsert_manual_bye(
                tournament_id,
                bye.player_id,
                bye.round_number,
                points,
                irrevocable=bye.irrevocable,
                reason=reason.strip(),
                correction=True,
            )
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error
        refreshed_rounds = self.repository.list_rounds(tournament_id)
        return CorrectionImpact(
            stale_rounds=tuple(
                item.round_number
                for item in refreshed_rounds
                if item.round_number > bye.round_number and item.pairings_stale
            ),
            protected_rounds=tuple(
                item.round_number
                for item in refreshed_rounds
                if item.round_number > bye.round_number
                and item.status in {"in_progress", "completed", "reopened"}
            ),
        )

    def generate_first_round(
        self, tournament_id: int, *, rng: ShuffleSource | None = None
    ) -> RoundOnePlan:
        tournament = self._editable_tournament(tournament_id)
        if self.repository.round_exists(tournament_id, 1):
            raise TournamentError("Round 1 has already been generated.")
        players = self.repository.list_players(tournament_id)
        if not players:
            raise TournamentError("Register at least one player before pairing.")
        manual_bye_player_ids = {
            bye.player_id
            for bye in self.repository.list_byes(tournament_id, 1)
            if bye.kind == "manual"
        }
        ranked_players = rank_first_round_players(players, rng)
        available = [
            player
            for player in ranked_players
            if player.id not in manual_bye_player_ids
        ]
        future_requested_bye_player_ids = frozenset(
            bye.player_id
            for bye in self.repository.list_byes(tournament_id)
            if bye.kind == "manual"
            and bye.points == 0.5
            and bye.round_number > 1
        )
        plan = make_first_round_pairings_from_ranked(
            available,
            first_board_top_color=tournament.first_board_top_color,
            full_point_bye_ineligible_ids=future_requested_bye_player_ids,
            pairing_number_player_ids=tuple(
                player.id for player in ranked_players
            ),
        )
        try:
            self.repository.save_first_round_plan(tournament_id, plan)
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error
        return plan

    def _later_round_pairing_request(
        self,
        tournament_id: int,
        round_number: int,
        *,
        settings: SwissPairingSettings | None = None,
        allow_existing_unstarted: bool = False,
    ) -> SwissPairingRequest:
        """Build a database-independent snapshot for the pure Swiss engine."""

        tournament = self._editable_tournament(tournament_id)
        if isinstance(round_number, bool) or not isinstance(round_number, int):
            raise ValidationError("Pairing round must be a whole number.")
        if not 2 <= round_number <= tournament.number_of_rounds:
            raise ValidationError(
                f"Later-round pairing must be between round 2 and {tournament.number_of_rounds}."
            )
        existing_round = self.repository.get_round(tournament_id, round_number)
        if existing_round is not None:
            if not allow_existing_unstarted:
                raise TournamentError(
                    f"Round {round_number} has already been generated; existing pairings are never replaced by this action."
                )
            if existing_round.status != "paired":
                raise TournamentError(
                    "Only an unstarted round can be regenerated; in-progress and completed rounds are preserved."
                )
            if any(
                pairing.result != "pending"
                for pairing in self.repository.list_pairings(
                    tournament_id, round_number
                )
            ):
                raise TournamentError(
                    "A round with recorded results cannot be regenerated."
                )
        elif round_number != tournament.current_round + 1:
            raise TournamentError(
                f"Round {round_number} cannot be generated next; the current round is {tournament.current_round}."
            )
        prior_rounds = {
            record.round_number: record
            for record in self.repository.list_rounds(tournament_id)
            if record.round_number < round_number
        }
        for prior_number in range(1, round_number):
            record = prior_rounds.get(prior_number)
            if record is None:
                raise TournamentError(f"Round {prior_number} has not been generated.")
            if record.pairings_stale:
                raise TournamentError(
                    f"Round {prior_number} pairings require director review before advancing."
                )
            if record.status != "completed":
                if prior_number == round_number - 1:
                    self.require_round_results_complete(
                        tournament_id, prior_number
                    )
                raise TournamentError(
                    f"Round {prior_number} must be completed before generating round {round_number}."
                )
        players = self.repository.list_players(tournament_id, active_only=False)
        pairings = [
            pairing
            for pairing in self.repository.list_pairings(tournament_id)
            if pairing.round_number < round_number
        ]
        byes = self.repository.list_byes(tournament_id)
        current_bye_ids = {
            bye.player_id
            for bye in byes
            if bye.round_number == round_number and bye.kind == "manual"
        }
        pairing_numbers = self.repository.pairing_numbers(tournament_id)
        scores = {
            standing.player_id: standing.points
            for standing in self.standings(
                tournament_id, through_round=round_number - 1
            )
        }

        played_opponents: dict[int, set[int]] = {
            player.id: set() for player in players
        }
        unplayed_opponents: dict[int, set[int]] = {
            player.id: set() for player in players
        }
        colors: dict[int, list[str | None]] = {
            player.id: [None] * (round_number - 1) for player in players
        }
        unplayed_forfeit_wins: dict[int, int] = {
            player.id: 0 for player in players
        }
        for pairing in pairings:
            if pairing.result == "pending":
                continue
            if pairing.result_type == "played" or pairing.played_before_forfeit:
                played_opponents[pairing.white_player_id].add(
                    pairing.black_player_id
                )
                played_opponents[pairing.black_player_id].add(
                    pairing.white_player_id
                )
                colors[pairing.white_player_id][pairing.round_number - 1] = "white"
                colors[pairing.black_player_id][pairing.round_number - 1] = "black"
            else:
                unplayed_opponents[pairing.white_player_id].add(
                    pairing.black_player_id
                )
                unplayed_opponents[pairing.black_player_id].add(
                    pairing.white_player_id
                )
                if pairing.result == "white_win":
                    unplayed_forfeit_wins[pairing.white_player_id] += 1
                elif pairing.result == "black_win":
                    unplayed_forfeit_wins[pairing.black_player_id] += 1

        full_bye_counts: dict[int, int] = {player.id: 0 for player in players}
        half_bye_commitments: set[int] = set()
        for bye in byes:
            if bye.round_number < round_number and bye.kind == "automatic_full":
                full_bye_counts[bye.player_id] += 1
            if bye.kind == "manual" and bye.points == 0.5:
                half_bye_commitments.add(bye.player_id)

        snapshot = tuple(
            SwissPlayerState(
                player_id=player.id,
                pairing_number=pairing_numbers[player.id],
                rating=player.rating,
                score=scores[player.id],
                is_unrated=player.is_unrated,
                active=player.active,
                eligible_this_round=player.id not in current_bye_ids,
                played_opponents=frozenset(played_opponents[player.id]),
                unplayed_opponents=frozenset(unplayed_opponents[player.id]),
                color_history=tuple(colors[player.id]),
                full_point_byes=full_bye_counts[player.id],
                unplayed_forfeit_wins=unplayed_forfeit_wins[player.id],
                committed_half_point_bye=(
                    player.id in half_bye_commitments
                ),
            )
            for player in players
        )
        return SwissPairingRequest(
            tournament_id=tournament_id,
            round_number=round_number,
            total_rounds=tournament.number_of_rounds,
            players=snapshot,
            settings=settings
            or SwissPairingSettings(pairing_policy=tournament.pairing_policy),
        )

    def propose_later_round(
        self,
        tournament_id: int,
        round_number: int,
        *,
        settings: SwissPairingSettings | None = None,
    ) -> SwissPairingPlan:
        """Return a proposal without writing pairings, byes, or audit records."""

        request = self._later_round_pairing_request(
            tournament_id, round_number, settings=settings
        )
        try:
            return generate_swiss_pairings(request)
        except SwissPairingError as error:
            raise TournamentError(str(error)) from error

    def propose_round_regeneration(
        self,
        tournament_id: int,
        round_number: int,
    ) -> SwissPairingPlan:
        """Preview a replacement for an existing round that has not started."""

        request = self._later_round_pairing_request(
            tournament_id,
            round_number,
            allow_existing_unstarted=True,
        )
        try:
            return generate_swiss_pairings(request)
        except SwissPairingError as error:
            raise TournamentError(str(error)) from error

    def regenerate_later_round(
        self,
        tournament_id: int,
        round_number: int,
        *,
        confirmed: bool,
        expected_plan: SwissPairingPlan | None,
        reason: str,
    ) -> SwissPairingPlan:
        """Recompute and atomically replace only an explicitly confirmed unstarted round."""

        if not confirmed:
            raise ValidationError(
                "Confirm regeneration before replacing existing pairings."
            )
        if not reason.strip():
            raise ValidationError("Record why the round is being regenerated.")
        plan = self.propose_round_regeneration(tournament_id, round_number)
        if expected_plan is None or plan != expected_plan:
            raise ValidationError(
                "Tournament data changed after the regeneration preview. Review a fresh proposal before confirming."
            )
        try:
            self.repository.replace_swiss_round_plan(
                plan, reason=reason.strip()
            )
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error
        return plan

    def generate_later_round(
        self,
        tournament_id: int,
        round_number: int,
        *,
        confirmed: bool,
        expected_plan: SwissPairingPlan | None = None,
        settings: SwissPairingSettings | None = None,
    ) -> SwissPairingPlan:
        """Recompute and atomically commit a director-confirmed proposal."""

        if not confirmed:
            raise ValidationError(
                "Review the proposed Swiss pairings and confirm before committing them."
            )
        plan = self.propose_later_round(
            tournament_id, round_number, settings=settings
        )
        if expected_plan is not None and plan != expected_plan:
            raise ValidationError(
                "Tournament data changed after the preview. Review a fresh Swiss pairing proposal before committing."
            )
        try:
            self.repository.save_swiss_round_plan(plan)
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error
        return plan

    def save_results(
        self,
        tournament_id: int,
        results: Mapping[int, str],
        *,
        reason: str | None = None,
    ) -> CorrectionImpact:
        self._editable_tournament(tournament_id)
        existing = {
            pairing.id: pairing
            for pairing in self.repository.list_pairings(tournament_id)
        }
        for pairing_id, result in results.items():
            if pairing_id not in existing:
                raise TournamentError(f"Pairing {pairing_id} not found.")
            if result not in RESULT_SPECS:
                raise ValidationError(f"Unknown game result: {result}")
        round_numbers = {existing[pairing_id].round_number for pairing_id in results}
        if len(round_numbers) > 1:
            raise ValidationError("Save results one round at a time.")
        if round_numbers:
            round_record = self.repository.get_round(
                tournament_id, next(iter(round_numbers))
            )
            if round_record is not None and round_record.status == "reopened":
                if not reason or not reason.strip():
                    raise ValidationError("Enter a reason for the result correction.")
        try:
            return self.repository.update_pairing_results(
                tournament_id,
                (
                    (pairing_id, *RESULT_SPECS[result])
                    for pairing_id, result in results.items()
                ),
                reason=reason.strip() if reason else None,
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def start_round(self, tournament_id: int, round_number: int) -> RoundRecord:
        self._editable_tournament(tournament_id)
        try:
            return self.repository.start_round(tournament_id, round_number)
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def reopen_round(
        self, tournament_id: int, round_number: int, *, reason: str
    ) -> RoundRecord:
        self._editable_tournament(tournament_id)
        if not reason.strip():
            raise ValidationError("Enter a reason for reopening the round.")
        try:
            return self.repository.reopen_round(
                tournament_id, round_number, reason.strip()
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def complete_reopened_round(
        self, tournament_id: int, round_number: int, *, reason: str
    ) -> RoundRecord:
        self._editable_tournament(tournament_id)
        if not reason.strip():
            raise ValidationError("Enter a note before completing the correction.")
        try:
            return self.repository.complete_reopened_round(
                tournament_id, round_number, reason.strip()
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def keep_existing_pairings(
        self, tournament_id: int, round_number: int, *, reason: str
    ) -> RoundRecord:
        self._editable_tournament(tournament_id)
        if not reason.strip():
            raise ValidationError(
                "Record why the existing pairings should be kept."
            )
        try:
            return self.repository.acknowledge_stale_pairings(
                tournament_id, round_number, reason.strip()
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def replace_round_pairings(
        self,
        tournament_id: int,
        round_number: int,
        games: Sequence[PairingGame],
        *,
        confirmed: bool,
        reason: str,
    ) -> RoundRecord:
        self._editable_tournament(tournament_id)
        if not confirmed:
            raise ValidationError(
                "Confirm replacement before changing existing pairings."
            )
        if not reason.strip():
            raise ValidationError("Record why the pairings are being replaced.")
        try:
            return self.repository.replace_round_pairings(
                tournament_id, round_number, games, reason=reason.strip()
            )
        except (RepositoryError, sqlite3.IntegrityError) as error:
            raise TournamentError(str(error)) from error

    def undo_result_correction(
        self, tournament_id: int, audit_id: int, *, reason: str
    ) -> CorrectionImpact:
        self._editable_tournament(tournament_id)
        if not reason.strip():
            raise ValidationError("Enter a reason for undoing the correction.")
        try:
            return self.repository.undo_result_correction(
                tournament_id, audit_id, reason.strip()
            )
        except RepositoryError as error:
            raise TournamentError(str(error)) from error

    def require_round_results_complete(
        self, tournament_id: int, round_number: int
    ) -> None:
        tournament = self._tournament(tournament_id)
        if not 1 <= round_number <= tournament.number_of_rounds:
            raise ValidationError(
                f"Round must be between 1 and {tournament.number_of_rounds}."
            )
        if not self.repository.round_exists(tournament_id, round_number):
            raise TournamentError(f"Round {round_number} has not been paired.")
        round_record = self.repository.get_round(tournament_id, round_number)
        if round_record is not None and round_record.pairings_stale:
            raise TournamentError(
                f"Round {round_number} pairings require review before advancing."
            )
        pending = sum(
            pairing.result == "pending"
            for pairing in self.repository.list_pairings(
                tournament_id, round_number
            )
        )
        if pending:
            noun = "result" if pending == 1 else "results"
            raise TournamentError(
                f"Round {round_number} still has {pending} pending {noun}. "
                "Enter every result before advancing."
            )

    def standings(
        self, tournament_id: int, *, through_round: int | None = None
    ) -> list[Standing]:
        tournament = self._tournament(tournament_id)
        last_round = tournament.current_round if through_round is None else through_round
        if not 0 <= last_round <= tournament.number_of_rounds:
            raise ValidationError(
                f"Standings round must be between 0 and {tournament.number_of_rounds}."
            )
        return calculate_standings(
            self.repository.list_players(tournament_id, active_only=False),
            self.repository.list_pairings(tournament_id),
            self.repository.list_byes(tournament_id),
            through_round=last_round,
        )

    def round_result_entries(
        self, tournament_id: int, *, through_round: int | None = None
    ) -> list[RoundResultEntry]:
        tournament = self._tournament(tournament_id)
        last_round = tournament.current_round if through_round is None else through_round
        if not 0 <= last_round <= tournament.number_of_rounds:
            raise ValidationError(
                f"Standings round must be between 0 and {tournament.number_of_rounds}."
            )
        players = self.repository.list_players(tournament_id, active_only=False)
        pairings = self.repository.list_pairings(tournament_id)
        byes = self.repository.list_byes(tournament_id)
        displayed_standings = calculate_standings(
            players,
            pairings,
            byes,
            through_round=last_round,
        )
        opponent_ranks = {
            standing.player_id: rank
            for rank, standing in enumerate(displayed_standings, start=1)
        }
        return build_round_result_entries(
            players,
            pairings,
            byes,
            opponent_ranks=opponent_ranks,
            through_round=last_round,
        )

    def color_histories(
        self, tournament_id: int, *, through_round: int | None = None
    ) -> tuple[PlayerColorHistory, ...]:
        """Derive actual and projected colors from game and bye records."""

        tournament = self._tournament(tournament_id)
        last_round = tournament.current_round if through_round is None else through_round
        if not 0 <= last_round <= tournament.number_of_rounds:
            raise ValidationError(
                f"Color-history round must be between 0 and {tournament.number_of_rounds}."
            )
        return build_color_histories(
            self.repository.list_players(tournament_id, active_only=False),
            self.repository.list_pairings(tournament_id),
            self.repository.list_byes(tournament_id),
            self.repository.list_rounds(tournament_id),
            pairing_numbers=self.repository.pairing_numbers(tournament_id),
            through_round=last_round,
        )

    def rounds(self, tournament_id: int) -> Sequence[RoundRecord]:
        self._tournament(tournament_id)
        return self.repository.list_rounds(tournament_id)

    def round_exists(self, tournament_id: int, round_number: int) -> bool:
        self._tournament(tournament_id)
        return self.repository.round_exists(tournament_id, round_number)

    def pairings(
        self, tournament_id: int, round_number: int | None = None
    ) -> Sequence[PairingRecord]:
        self._tournament(tournament_id)
        return self.repository.list_pairings(tournament_id, round_number)

    def byes(
        self, tournament_id: int, round_number: int | None = None
    ) -> Sequence[ByeRecord]:
        self._tournament(tournament_id)
        return self.repository.list_byes(tournament_id, round_number)

    def pairing_numbers(self, tournament_id: int) -> dict[int, int]:
        self._tournament(tournament_id)
        return self.repository.pairing_numbers(tournament_id)

    def audit_log(
        self,
        tournament_id: int,
        *,
        round_number: int | None = None,
        limit: int = 100,
    ) -> Sequence[AuditRecord]:
        self._tournament(tournament_id)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValidationError("Audit log limit must be a positive whole number.")
        return self.repository.list_audit_log(
            tournament_id, round_number=round_number, limit=limit
        )

    def players(
        self, tournament_id: int, *, active_only: bool = True
    ) -> Sequence[Player]:
        self._tournament(tournament_id)
        return self.repository.list_players(
            tournament_id, active_only=active_only
        )
