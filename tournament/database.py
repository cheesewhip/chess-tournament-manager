from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from .models import (
    AuditRecord,
    ByeRecord,
    CorrectionImpact,
    PairingRecord,
    PairingGame,
    Player,
    PlayerInput,
    PlayerUpdate,
    RoundOnePlan,
    RoundRecord,
    Tournament,
    TournamentResetSummary,
)

if TYPE_CHECKING:
    from .swiss import SwissPairingPlan


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tournaments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 120),
    number_of_rounds INTEGER NOT NULL CHECK (number_of_rounds BETWEEN 1 AND 20),
    first_board_top_color TEXT NOT NULL DEFAULT 'white'
        CHECK (first_board_top_color IN ('white', 'black')),
    pairing_policy TEXT NOT NULL DEFAULT 'uscf_standard'
        CHECK (pairing_policy IN ('uscf_standard', 'club_closer_scores')),
    current_round INTEGER NOT NULL DEFAULT 0 CHECK (current_round >= 0),
    status TEXT NOT NULL DEFAULT 'setup'
        CHECK (status IN ('setup', 'in_progress', 'completed')),
    completed_at TEXT,
    final_standings_needs_review INTEGER NOT NULL DEFAULT 0
        CHECK (final_standings_needs_review IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS players (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    name TEXT NOT NULL CHECK (length(trim(name)) BETWEEN 1 AND 100),
    rating INTEGER CHECK (rating BETWEEN 0 AND 4000),
    us_chess_id TEXT,
    is_unrated INTEGER NOT NULL CHECK (is_unrated IN (0, 1)),
    registration_order INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CHECK (
        (is_unrated = 1 AND rating IS NULL) OR
        (is_unrated = 0 AND rating IS NOT NULL)
    ),
    UNIQUE (tournament_id, us_chess_id),
    UNIQUE (tournament_id, registration_order)
);

CREATE TABLE IF NOT EXISTS tournament_rounds (
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round_number INTEGER NOT NULL CHECK (round_number >= 1),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tournament_id, round_number)
);

CREATE TABLE IF NOT EXISTS pairings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    round_number INTEGER NOT NULL CHECK (round_number >= 1),
    board_number INTEGER NOT NULL CHECK (board_number >= 1),
    white_player_id INTEGER NOT NULL REFERENCES players(id),
    black_player_id INTEGER NOT NULL REFERENCES players(id),
    result TEXT NOT NULL DEFAULT 'pending'
        CHECK (result IN ('pending', 'white_win', 'draw', 'black_win')),
    result_type TEXT NOT NULL DEFAULT 'played'
        CHECK (result_type IN ('played', 'forfeit')),
    played_before_forfeit INTEGER NOT NULL DEFAULT 0
        CHECK (played_before_forfeit IN (0, 1)),
    original_result TEXT
        CHECK (original_result IN ('pending', 'white_win', 'draw', 'black_win')),
    original_result_type TEXT
        CHECK (original_result_type IN ('played', 'forfeit')),
    original_played_before_forfeit INTEGER
        CHECK (original_played_before_forfeit IN (0, 1)),
    updated_at TEXT,
    CHECK (
        played_before_forfeit = 0 OR
        (result_type = 'forfeit' AND result <> 'pending')
    ),
    CHECK (white_player_id <> black_player_id),
    UNIQUE (tournament_id, round_number, board_number),
    UNIQUE (tournament_id, round_number, white_player_id),
    UNIQUE (tournament_id, round_number, black_player_id)
);

CREATE TABLE IF NOT EXISTS byes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id),
    round_number INTEGER NOT NULL CHECK (round_number >= 1),
    points REAL NOT NULL CHECK (points IN (0.0, 0.5, 1.0)),
    kind TEXT NOT NULL CHECK (kind IN ('manual', 'automatic_full')),
    CHECK (
        (kind = 'manual' AND points IN (0.0, 0.5)) OR
        (kind = 'automatic_full' AND points = 1.0)
    ),
    UNIQUE (tournament_id, player_id, round_number)
);

CREATE TABLE IF NOT EXISTS round_one_seed_order (
    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
    player_id INTEGER NOT NULL REFERENCES players(id),
    seed INTEGER NOT NULL CHECK (seed >= 1),
    PRIMARY KEY (tournament_id, player_id),
    UNIQUE (tournament_id, seed)
);

CREATE INDEX IF NOT EXISTS idx_players_tournament
    ON players(tournament_id, active);
CREATE INDEX IF NOT EXISTS idx_pairings_round
    ON pairings(tournament_id, round_number);
CREATE INDEX IF NOT EXISTS idx_byes_round
    ON byes(tournament_id, round_number);
"""

LATEST_SCHEMA_VERSION = 4


MIGRATION_V1_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS byes_no_pairing_insert
    BEFORE INSERT ON byes
    BEGIN
        SELECT CASE WHEN EXISTS (
            SELECT 1 FROM pairings
            WHERE tournament_id = NEW.tournament_id
              AND round_number = NEW.round_number
              AND (white_player_id = NEW.player_id OR black_player_id = NEW.player_id)
        ) THEN RAISE(ABORT, 'player already has a game pairing for this round') END;
        SELECT CASE WHEN NOT EXISTS (
            SELECT 1 FROM players
            WHERE id = NEW.player_id AND tournament_id = NEW.tournament_id
        ) THEN RAISE(ABORT, 'bye player does not belong to this tournament') END;
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS pairings_no_assignment_conflict_insert
    BEFORE INSERT ON pairings
    BEGIN
        SELECT CASE WHEN EXISTS (
            SELECT 1 FROM byes
            WHERE tournament_id = NEW.tournament_id
              AND round_number = NEW.round_number
              AND player_id IN (NEW.white_player_id, NEW.black_player_id)
        ) THEN RAISE(ABORT, 'player already has a bye for this round') END;
        SELECT CASE WHEN EXISTS (
            SELECT 1 FROM pairings
            WHERE tournament_id = NEW.tournament_id
              AND round_number = NEW.round_number
              AND (
                  white_player_id IN (NEW.white_player_id, NEW.black_player_id)
                  OR black_player_id IN (NEW.white_player_id, NEW.black_player_id)
              )
        ) THEN RAISE(ABORT, 'player already has a game pairing for this round') END;
        SELECT CASE WHEN (
            NOT EXISTS (SELECT 1 FROM players WHERE id = NEW.white_player_id AND tournament_id = NEW.tournament_id)
            OR NOT EXISTS (SELECT 1 FROM players WHERE id = NEW.black_player_id AND tournament_id = NEW.tournament_id)
        ) THEN RAISE(ABORT, 'pairing player does not belong to this tournament') END;
    END
    """,
)


class RepositoryError(RuntimeError):
    pass


class Repository:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    def initialize(self) -> None:
        with closing(self._connect()) as connection:
            connection.executescript(SCHEMA)
            self._migrate(connection)

    @staticmethod
    def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
        return {
            row["name"]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }

    def _migrate(self, connection: sqlite3.Connection) -> None:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version >= LATEST_SCHEMA_VERSION:
            connection.commit()
            return

        try:
            connection.execute("BEGIN IMMEDIATE")
            tournament_columns = self._columns(connection, "tournaments")
            for name, definition in (
                ("half_point_bye_limit", "INTEGER NOT NULL DEFAULT 1 CHECK (half_point_bye_limit >= 0)"),
                ("half_point_bye_rounds", "TEXT NOT NULL DEFAULT '[]'"),
                ("bye_request_deadline", "TEXT"),
                ("irrevocable_bye_rounds", "TEXT NOT NULL DEFAULT '[]'"),
                (
                    "pairing_policy",
                    "TEXT NOT NULL DEFAULT 'uscf_standard' CHECK (pairing_policy IN ('uscf_standard', 'club_closer_scores'))",
                ),
                (
                    "status",
                    "TEXT NOT NULL DEFAULT 'setup' CHECK (status IN ('setup', 'in_progress', 'completed'))",
                ),
                ("completed_at", "TEXT"),
                (
                    "final_standings_needs_review",
                    "INTEGER NOT NULL DEFAULT 0 CHECK (final_standings_needs_review IN (0, 1))",
                ),
            ):
                if name not in tournament_columns:
                    connection.execute(
                        f"ALTER TABLE tournaments ADD COLUMN {name} {definition}"
                    )

            round_columns = self._columns(connection, "tournament_rounds")
            for name, definition in (
                ("status", "TEXT NOT NULL DEFAULT 'paired' CHECK (status IN ('paired', 'in_progress', 'completed', 'reopened'))"),
                ("pairings_stale", "INTEGER NOT NULL DEFAULT 0 CHECK (pairings_stale IN (0, 1))"),
                ("stale_reason", "TEXT"),
                ("started_at", "TEXT"),
                ("completed_at", "TEXT"),
                ("reopened_at", "TEXT"),
                ("updated_at", "TEXT"),
            ):
                if name not in round_columns:
                    connection.execute(
                        f"ALTER TABLE tournament_rounds ADD COLUMN {name} {definition}"
                    )

            pairing_columns = self._columns(connection, "pairings")
            for name, definition in (
                ("result_type", "TEXT NOT NULL DEFAULT 'played' CHECK (result_type IN ('played', 'forfeit'))"),
                ("original_result", "TEXT CHECK (original_result IN ('pending', 'white_win', 'draw', 'black_win'))"),
                ("original_result_type", "TEXT CHECK (original_result_type IN ('played', 'forfeit'))"),
                ("played_before_forfeit", "INTEGER NOT NULL DEFAULT 0 CHECK (played_before_forfeit IN (0, 1))"),
                ("original_played_before_forfeit", "INTEGER CHECK (original_played_before_forfeit IN (0, 1))"),
                ("updated_at", "TEXT"),
            ):
                if name not in pairing_columns:
                    connection.execute(
                        f"ALTER TABLE pairings ADD COLUMN {name} {definition}"
                    )

            bye_columns = self._columns(connection, "byes")
            for name, definition in (
                ("requested_at", "TEXT"),
                ("irrevocable", "INTEGER NOT NULL DEFAULT 0 CHECK (irrevocable IN (0, 1))"),
                ("updated_at", "TEXT"),
            ):
                if name not in bye_columns:
                    connection.execute(
                        f"ALTER TABLE byes ADD COLUMN {name} {definition}"
                    )

            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tournament_id INTEGER NOT NULL REFERENCES tournaments(id) ON DELETE CASCADE,
                    entity_type TEXT NOT NULL,
                    entity_id INTEGER,
                    round_number INTEGER,
                    action TEXT NOT NULL,
                    old_value TEXT,
                    new_value TEXT,
                    reason TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    undone_at TEXT,
                    undo_of_id INTEGER REFERENCES audit_log(id)
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_tournament ON audit_log(tournament_id, id DESC)"
            )
            for trigger in MIGRATION_V1_TRIGGERS:
                connection.execute(trigger)

            tournaments = connection.execute(
                "SELECT id, number_of_rounds FROM tournaments"
            ).fetchall()
            for row in tournaments:
                allowed_rounds = json.dumps(
                    list(range(1, row["number_of_rounds"] + 1))
                )
                connection.execute(
                    """
                    UPDATE tournaments
                    SET half_point_bye_rounds = CASE
                            WHEN half_point_bye_rounds = '[]' THEN ?
                            ELSE half_point_bye_rounds
                        END,
                        half_point_bye_limit = MAX(
                            half_point_bye_limit,
                            COALESCE((
                                SELECT MAX(bye_count) FROM (
                                    SELECT COUNT(*) AS bye_count
                                    FROM byes
                                    WHERE tournament_id = tournaments.id
                                      AND kind = 'manual' AND points = 0.5
                                    GROUP BY player_id
                                )
                            ), 0)
                        )
                    WHERE id = ?
                    """,
                    (allowed_rounds, row["id"]),
                )

            connection.execute(
                """
                UPDATE pairings
                SET original_result = result,
                    original_result_type = result_type,
                    original_played_before_forfeit = played_before_forfeit,
                    updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP)
                WHERE result <> 'pending' AND original_result IS NULL
                """
            )
            connection.execute(
                """
                UPDATE pairings
                SET original_played_before_forfeit = played_before_forfeit
                WHERE result <> 'pending'
                  AND original_played_before_forfeit IS NULL
                """
            )
            connection.execute(
                """
                UPDATE byes
                SET requested_at = COALESCE(requested_at, CURRENT_TIMESTAMP),
                    updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP)
                """
            )
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = CASE WHEN EXISTS (
                        SELECT 1 FROM pairings p
                        WHERE p.tournament_id = tournament_rounds.tournament_id
                          AND p.round_number = tournament_rounds.round_number
                          AND p.result = 'pending'
                    ) THEN 'paired' ELSE 'completed' END,
                    completed_at = CASE WHEN NOT EXISTS (
                        SELECT 1 FROM pairings p
                        WHERE p.tournament_id = tournament_rounds.tournament_id
                          AND p.round_number = tournament_rounds.round_number
                          AND p.result = 'pending'
                    ) THEN COALESCE(completed_at, CURRENT_TIMESTAMP) ELSE completed_at END,
                    updated_at = COALESCE(updated_at, CURRENT_TIMESTAMP)
                """
            )
            connection.execute(
                """
                UPDATE tournaments
                SET status = CASE
                        WHEN status = 'completed' THEN 'completed'
                        WHEN current_round > 0 THEN 'in_progress'
                        ELSE 'setup'
                    END
                """
            )
            connection.execute(f"PRAGMA user_version = {LATEST_SCHEMA_VERSION}")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    @staticmethod
    def _tournament(row: sqlite3.Row) -> Tournament:
        return Tournament(
            id=row["id"],
            name=row["name"],
            number_of_rounds=row["number_of_rounds"],
            first_board_top_color=row["first_board_top_color"],
            current_round=row["current_round"],
            half_point_bye_limit=row["half_point_bye_limit"],
            half_point_bye_rounds=tuple(json.loads(row["half_point_bye_rounds"])),
            bye_request_deadline=row["bye_request_deadline"],
            irrevocable_bye_rounds=tuple(json.loads(row["irrevocable_bye_rounds"])),
            # The legacy column is retained so existing SQLite CHECK constraints
            # need not be rebuilt. Both former values now mean Score-First Swiss.
            pairing_policy="score_first",
            status=row["status"],
            completed_at=row["completed_at"],
            final_standings_needs_review=bool(
                row["final_standings_needs_review"]
            ),
        )

    @staticmethod
    def _player(row: sqlite3.Row) -> Player:
        return Player(
            id=row["id"],
            tournament_id=row["tournament_id"],
            name=row["name"],
            rating=row["rating"],
            us_chess_id=row["us_chess_id"],
            is_unrated=bool(row["is_unrated"]),
            registration_order=row["registration_order"],
            active=bool(row["active"]),
        )

    @staticmethod
    def _pairing(row: sqlite3.Row) -> PairingRecord:
        return PairingRecord(
            id=row["id"],
            tournament_id=row["tournament_id"],
            round_number=row["round_number"],
            board_number=row["board_number"],
            white_player_id=row["white_player_id"],
            black_player_id=row["black_player_id"],
            result=row["result"],
            result_type=row["result_type"],
            original_result=row["original_result"],
            original_result_type=row["original_result_type"],
            played_before_forfeit=bool(row["played_before_forfeit"]),
            original_played_before_forfeit=(
                bool(row["original_played_before_forfeit"])
                if row["original_played_before_forfeit"] is not None
                else None
            ),
        )

    @staticmethod
    def _bye(row: sqlite3.Row) -> ByeRecord:
        return ByeRecord(
            id=row["id"],
            tournament_id=row["tournament_id"],
            player_id=row["player_id"],
            round_number=row["round_number"],
            points=float(row["points"]),
            kind=row["kind"],
            requested_at=row["requested_at"],
            irrevocable=bool(row["irrevocable"]),
        )

    @staticmethod
    def _round(row: sqlite3.Row) -> RoundRecord:
        return RoundRecord(
            tournament_id=row["tournament_id"],
            round_number=row["round_number"],
            status=row["status"],
            pairings_stale=bool(row["pairings_stale"]),
            stale_reason=row["stale_reason"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            reopened_at=row["reopened_at"],
        )

    @staticmethod
    def _audit(row: sqlite3.Row) -> AuditRecord:
        return AuditRecord(
            id=row["id"],
            tournament_id=row["tournament_id"],
            entity_type=row["entity_type"],
            entity_id=row["entity_id"],
            round_number=row["round_number"],
            action=row["action"],
            old_value=row["old_value"],
            new_value=row["new_value"],
            reason=row["reason"],
            created_at=row["created_at"],
            undone_at=row["undone_at"],
            undo_of_id=row["undo_of_id"],
        )

    def create_tournament(
        self,
        name: str,
        number_of_rounds: int,
        first_board_top_color: str,
        pairing_policy: str = "score_first",
    ) -> Tournament:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                INSERT INTO tournaments (
                    name, number_of_rounds, first_board_top_color,
                    pairing_policy, half_point_bye_rounds
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    name,
                    number_of_rounds,
                    first_board_top_color,
                    "uscf_standard",
                    json.dumps(list(range(1, number_of_rounds + 1))),
                ),
            )
            tournament_id = cursor.lastrowid
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        if row is None:
            raise RepositoryError("Tournament was not created")
        return self._tournament(row)

    def list_tournaments(self) -> list[Tournament]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM tournaments ORDER BY created_at, id"
            ).fetchall()
        return [self._tournament(row) for row in rows]

    def get_tournament(self, tournament_id: int) -> Tournament | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        return self._tournament(row) if row else None

    def update_tournament(
        self,
        tournament_id: int,
        *,
        name: str,
        number_of_rounds: int,
        first_board_top_color: str,
        pairing_policy: str,
    ) -> Tournament:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
            if existing is None:
                raise RepositoryError("Tournament not found")
            allowed_bye_rounds = [
                round_number
                for round_number in json.loads(existing["half_point_bye_rounds"])
                if round_number <= number_of_rounds
            ]
            irrevocable_bye_rounds = [
                round_number
                for round_number in json.loads(existing["irrevocable_bye_rounds"])
                if round_number <= number_of_rounds
            ]
            connection.execute(
                """
                UPDATE tournaments
                SET name = ?, number_of_rounds = ?, first_board_top_color = ?,
                    pairing_policy = ?,
                    half_point_bye_limit = MIN(half_point_bye_limit, ?),
                    half_point_bye_rounds = ?, irrevocable_bye_rounds = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    name,
                    number_of_rounds,
                    first_board_top_color,
                    "uscf_standard",
                    number_of_rounds,
                    json.dumps(allowed_bye_rounds),
                    json.dumps(irrevocable_bye_rounds),
                    tournament_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        if row is None:
            raise RepositoryError("Tournament not found")
        return self._tournament(row)

    def update_bye_policy(
        self,
        tournament_id: int,
        *,
        half_point_bye_limit: int,
        half_point_bye_rounds: Sequence[int],
        bye_request_deadline: str | None,
        irrevocable_bye_rounds: Sequence[int],
    ) -> Tournament:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE tournaments
                SET half_point_bye_limit = ?, half_point_bye_rounds = ?,
                    bye_request_deadline = ?, irrevocable_bye_rounds = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    half_point_bye_limit,
                    json.dumps(list(half_point_bye_rounds)),
                    bye_request_deadline,
                    json.dumps(list(irrevocable_bye_rounds)),
                    tournament_id,
                ),
            )
            if cursor.rowcount != 1:
                raise RepositoryError("Tournament not found")
            if irrevocable_bye_rounds:
                placeholders = ",".join("?" for _ in irrevocable_bye_rounds)
                connection.execute(
                    f"""
                    UPDATE byes
                    SET irrevocable = CASE
                            WHEN points = 0.5 AND round_number IN ({placeholders}) THEN 1
                            ELSE 0
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE tournament_id = ? AND kind = 'manual'
                    """,
                    (*irrevocable_bye_rounds, tournament_id),
                )
            else:
                connection.execute(
                    """
                    UPDATE byes SET irrevocable = 0, updated_at = CURRENT_TIMESTAMP
                    WHERE tournament_id = ? AND kind = 'manual'
                    """,
                    (tournament_id,),
                )
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        if row is None:
            raise RepositoryError("Tournament not found")
        return self._tournament(row)

    def complete_tournament(
        self,
        tournament_id: int,
        *,
        final_standings: Sequence[dict[str, object]],
    ) -> Tournament:
        """Atomically validate and freeze a finished tournament."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            tournament = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
            if tournament is None:
                raise RepositoryError("Tournament not found")
            if tournament["status"] == "completed":
                raise RepositoryError("Tournament is already completed")
            if tournament["current_round"] != tournament["number_of_rounds"]:
                raise RepositoryError(
                    "The final scheduled round has not been generated"
                )
            rounds = connection.execute(
                """
                SELECT round_number, status, pairings_stale
                FROM tournament_rounds
                WHERE tournament_id = ?
                ORDER BY round_number
                """,
                (tournament_id,),
            ).fetchall()
            expected_rounds = list(range(1, tournament["number_of_rounds"] + 1))
            if [row["round_number"] for row in rounds] != expected_rounds:
                raise RepositoryError("One or more scheduled rounds are missing")
            if any(row["status"] != "completed" for row in rounds):
                raise RepositoryError("Every scheduled round must be completed")
            if any(row["pairings_stale"] for row in rounds):
                raise RepositoryError(
                    "Potentially outdated pairings require director review"
                )
            pending = connection.execute(
                """
                SELECT COUNT(*) FROM pairings
                WHERE tournament_id = ? AND result = 'pending'
                """,
                (tournament_id,),
            ).fetchone()[0]
            if pending:
                raise RepositoryError(
                    f"Tournament still has {pending} pending result(s)"
                )
            connection.execute(
                """
                UPDATE tournaments
                SET status = 'completed', completed_at = CURRENT_TIMESTAMP,
                    final_standings_needs_review = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tournament_id,),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="tournament",
                entity_id=tournament_id,
                round_number=None,
                action="tournament_completed",
                old_value={
                    "status": tournament["status"],
                    "completed_at": tournament["completed_at"],
                },
                new_value={
                    "status": "completed",
                    "final_standings": list(final_standings),
                },
                reason="Director-confirmed tournament completion",
            )
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        return self._tournament(row)

    def reopen_tournament(
        self, tournament_id: int, *, reason: str
    ) -> Tournament:
        """Reopen a frozen tournament without altering event records."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            tournament = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
            if tournament is None:
                raise RepositoryError("Tournament not found")
            if tournament["status"] != "completed":
                raise RepositoryError("Only a completed tournament can be reopened")
            connection.execute(
                """
                UPDATE tournaments
                SET status = 'in_progress', completed_at = NULL,
                    final_standings_needs_review = 1,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tournament_id,),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="tournament",
                entity_id=tournament_id,
                round_number=None,
                action="tournament_reopened",
                old_value={
                    "status": "completed",
                    "completed_at": tournament["completed_at"],
                },
                new_value={
                    "status": "in_progress",
                    "final_standings_needs_review": True,
                },
                reason=reason,
            )
            row = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
        return self._tournament(row)

    def create_database_backup(self, tournament_id: int, *, mode: str) -> Path:
        """Create a consistent, recoverable full-database SQLite snapshot."""

        with self._connect() as source:
            if source.execute(
                "SELECT 1 FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone() is None:
                raise RepositoryError("Tournament not found")
            backup_dir = self.database_path.parent / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            target = backup_dir / (
                f"{self.database_path.stem}-tournament-{tournament_id}-"
                f"{mode}-{timestamp}-{uuid4().hex[:8]}.db"
            )
            try:
                with sqlite3.connect(target) as destination:
                    source.backup(destination)
                    integrity = destination.execute(
                        "PRAGMA integrity_check"
                    ).fetchone()[0]
                    if integrity != "ok":
                        raise RepositoryError(
                            f"Backup integrity check failed: {integrity}"
                        )
            except Exception:
                target.unlink(missing_ok=True)
                raise
        return target

    def reset_tournament(
        self,
        tournament_id: int,
        *,
        clear_players: bool,
        reactivate_players: bool,
    ) -> TournamentResetSummary:
        """Reset an event atomically while retaining its tournament settings."""

        mode = "full_reset" if clear_players else "restart"
        backup_path = self.create_database_backup(tournament_id, mode=mode)

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            tournament = connection.execute(
                "SELECT 1 FROM tournaments WHERE id = ?", (tournament_id,)
            ).fetchone()
            if tournament is None:
                raise RepositoryError("Tournament not found")

            rounds_removed = connection.execute(
                "SELECT COUNT(*) FROM tournament_rounds WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchone()[0]
            pairings_removed = connection.execute(
                "SELECT COUNT(*) FROM pairings WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchone()[0]
            players_before = connection.execute(
                "SELECT COUNT(*) FROM players WHERE tournament_id = ?",
                (tournament_id,),
            ).fetchone()[0]
            if clear_players:
                byes_removed = connection.execute(
                    "SELECT COUNT(*) FROM byes WHERE tournament_id = ?",
                    (tournament_id,),
                ).fetchone()[0]
            else:
                byes_removed = connection.execute(
                    """
                    SELECT COUNT(*) FROM byes
                    WHERE tournament_id = ? AND kind = 'automatic_full'
                    """,
                    (tournament_id,),
                ).fetchone()[0]

            connection.execute(
                "DELETE FROM pairings WHERE tournament_id = ?", (tournament_id,)
            )
            if clear_players:
                connection.execute(
                    "DELETE FROM byes WHERE tournament_id = ?", (tournament_id,)
                )
            else:
                connection.execute(
                    """
                    DELETE FROM byes
                    WHERE tournament_id = ? AND kind = 'automatic_full'
                    """,
                    (tournament_id,),
                )
            connection.execute(
                "DELETE FROM round_one_seed_order WHERE tournament_id = ?",
                (tournament_id,),
            )
            connection.execute(
                "DELETE FROM tournament_rounds WHERE tournament_id = ?",
                (tournament_id,),
            )
            if clear_players:
                connection.execute(
                    "DELETE FROM players WHERE tournament_id = ?", (tournament_id,)
                )
            elif reactivate_players:
                connection.execute(
                    "UPDATE players SET active = 1 WHERE tournament_id = ?",
                    (tournament_id,),
                )

            connection.execute(
                "DELETE FROM audit_log WHERE tournament_id = ?", (tournament_id,)
            )
            connection.execute(
                """
                UPDATE tournaments
                SET current_round = 0, status = 'setup', completed_at = NULL,
                    final_standings_needs_review = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tournament_id,),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="tournament",
                entity_id=tournament_id,
                round_number=None,
                action=(
                    "tournament_fully_reset"
                    if clear_players
                    else "tournament_restarted"
                ),
                old_value={
                    "rounds": rounds_removed,
                    "pairings": pairings_removed,
                    "byes_removed": byes_removed,
                    "players": players_before,
                },
                new_value={
                    "current_round": 0,
                    "players_retained": not clear_players,
                    "requested_byes_retained": not clear_players,
                    "players_reactivated": bool(
                        not clear_players and reactivate_players
                    ),
                    "backup_path": str(backup_path),
                },
                reason="Director-confirmed tournament reset",
            )

        return TournamentResetSummary(
            mode=mode,
            rounds_removed=rounds_removed,
            pairings_removed=pairings_removed,
            byes_removed=byes_removed,
            players_removed=players_before if clear_players else 0,
            backup_path=str(backup_path),
        )

    def add_players(
        self, tournament_id: int, players: Sequence[PlayerInput]
    ) -> list[Player]:
        if not players:
            return []
        added_ids: list[int] = []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            next_order = connection.execute(
                """
                SELECT COALESCE(MAX(registration_order), 0) + 1
                FROM players WHERE tournament_id = ?
                """,
                (tournament_id,),
            ).fetchone()[0]
            for offset, player in enumerate(players):
                cursor = connection.execute(
                    """
                    INSERT INTO players (
                        tournament_id, name, rating, us_chess_id, is_unrated,
                        registration_order
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tournament_id,
                        player.name,
                        player.rating,
                        player.us_chess_id,
                        int(player.is_unrated),
                        next_order + offset,
                    ),
                )
                added_ids.append(cursor.lastrowid)
            placeholders = ",".join("?" for _ in added_ids)
            rows = connection.execute(
                f"SELECT * FROM players WHERE id IN ({placeholders}) ORDER BY registration_order",
                added_ids,
            ).fetchall()
        return [self._player(row) for row in rows]

    def list_players(
        self, tournament_id: int, *, active_only: bool = True
    ) -> list[Player]:
        query = "SELECT * FROM players WHERE tournament_id = ?"
        params: list[object] = [tournament_id]
        if active_only:
            query += " AND active = 1"
        query += " ORDER BY registration_order"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._player(row) for row in rows]

    def update_players(
        self, tournament_id: int, players: Sequence[PlayerUpdate]
    ) -> None:
        if not players:
            return
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for player in players:
                existing = connection.execute(
                    """
                    SELECT * FROM players WHERE id = ? AND tournament_id = ?
                    """,
                    (player.id, tournament_id),
                ).fetchone()
                if existing is None:
                    raise RepositoryError(f"Player {player.id} not found")
                old_value = {
                    "name": existing["name"],
                    "rating": existing["rating"],
                    "us_chess_id": existing["us_chess_id"],
                    "is_unrated": bool(existing["is_unrated"]),
                    "active": bool(existing["active"]),
                }
                new_value = {
                    "name": player.name,
                    "rating": player.rating,
                    "us_chess_id": player.us_chess_id,
                    "is_unrated": player.is_unrated,
                    "active": player.active,
                }
                if old_value == new_value:
                    continue
                connection.execute(
                    """
                    UPDATE players
                    SET name = ?, rating = ?, us_chess_id = ?, is_unrated = ?,
                        active = ?
                    WHERE id = ? AND tournament_id = ?
                    """,
                    (
                        player.name,
                        player.rating,
                        player.us_chess_id,
                        int(player.is_unrated),
                        int(player.active),
                        player.id,
                        tournament_id,
                    ),
                )
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="player",
                    entity_id=player.id,
                    round_number=None,
                    action="player_updated",
                    old_value=old_value,
                    new_value=new_value,
                )
                if bool(existing["active"]) and not player.active:
                    future_byes = connection.execute(
                        """
                        SELECT b.* FROM byes b
                        WHERE b.tournament_id = ? AND b.player_id = ?
                          AND b.kind = 'manual'
                          AND NOT EXISTS (
                              SELECT 1 FROM tournament_rounds r
                              WHERE r.tournament_id = b.tournament_id
                                AND r.round_number = b.round_number
                          )
                        """,
                        (tournament_id, player.id),
                    ).fetchall()
                    for bye in future_byes:
                        self._insert_audit(
                            connection,
                            tournament_id=tournament_id,
                            entity_type="bye",
                            entity_id=bye["id"],
                            round_number=bye["round_number"],
                            action="bye_canceled_player_removed",
                            old_value={
                                "player_id": bye["player_id"],
                                "points": float(bye["points"]),
                                "kind": bye["kind"],
                            },
                            new_value=None,
                            reason="Player marked inactive",
                        )
                    connection.execute(
                        """
                        DELETE FROM byes
                        WHERE tournament_id = ? AND player_id = ?
                          AND kind = 'manual'
                          AND NOT EXISTS (
                              SELECT 1 FROM tournament_rounds r
                              WHERE r.tournament_id = byes.tournament_id
                                AND r.round_number = byes.round_number
                          )
                        """,
                        (tournament_id, player.id),
                    )

    def deactivate_player(self, tournament_id: int, player_id: int) -> None:
        self.deactivate_players(tournament_id, [player_id])

    def deactivate_players(
        self, tournament_id: int, player_ids: Sequence[int]
    ) -> None:
        if not player_ids:
            return
        placeholders = ",".join("?" for _ in player_ids)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                f"""
                SELECT * FROM players
                WHERE tournament_id = ? AND active = 1
                  AND id IN ({placeholders})
                """,
                (tournament_id, *player_ids),
            ).fetchall()
            if len(rows) != len(player_ids):
                raise RepositoryError("One or more active players were not found")
            cursor = connection.execute(
                f"""
                UPDATE players SET active = 0
                WHERE tournament_id = ? AND active = 1
                  AND id IN ({placeholders})
                """,
                (tournament_id, *player_ids),
            )
            if cursor.rowcount != len(player_ids):
                raise RepositoryError("One or more active players were not found")
            for row in rows:
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="player",
                    entity_id=row["id"],
                    round_number=None,
                    action="player_removed",
                    old_value={"active": True},
                    new_value={"active": False},
                    reason="Removed from the active roster",
                )
            future_byes = connection.execute(
                f"""
                SELECT b.* FROM byes b
                WHERE b.tournament_id = ? AND b.kind = 'manual'
                  AND b.player_id IN ({placeholders})
                  AND NOT EXISTS (
                      SELECT 1 FROM tournament_rounds r
                      WHERE r.tournament_id = b.tournament_id
                        AND r.round_number = b.round_number
                  )
                """,
                (tournament_id, *player_ids),
            ).fetchall()
            for bye in future_byes:
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="bye",
                    entity_id=bye["id"],
                    round_number=bye["round_number"],
                    action="bye_canceled_player_removed",
                    old_value={
                        "player_id": bye["player_id"],
                        "points": float(bye["points"]),
                        "kind": bye["kind"],
                    },
                    new_value=None,
                    reason="Player removed from the active roster",
                )
            connection.execute(
                f"""
                DELETE FROM byes
                WHERE tournament_id = ? AND kind = 'manual'
                  AND player_id IN ({placeholders})
                  AND NOT EXISTS (
                      SELECT 1 FROM tournament_rounds r
                      WHERE r.tournament_id = byes.tournament_id
                        AND r.round_number = byes.round_number
                  )
                """,
                (tournament_id, *player_ids),
            )

    def round_exists(self, tournament_id: int, round_number: int) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return row is not None

    def get_round(
        self, tournament_id: int, round_number: int
    ) -> RoundRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(row) if row else None

    def list_rounds(self, tournament_id: int) -> list[RoundRecord]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? ORDER BY round_number
                """,
                (tournament_id,),
            ).fetchall()
        return [self._round(row) for row in rows]

    @staticmethod
    def _insert_audit(
        connection: sqlite3.Connection,
        *,
        tournament_id: int,
        entity_type: str,
        entity_id: int | None,
        round_number: int | None,
        action: str,
        old_value: object | None,
        new_value: object | None,
        reason: str | None = None,
        undo_of_id: int | None = None,
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO audit_log (
                tournament_id, entity_type, entity_id, round_number, action,
                old_value, new_value, reason, undo_of_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tournament_id,
                entity_type,
                entity_id,
                round_number,
                action,
                None if old_value is None else json.dumps(old_value, sort_keys=True),
                None if new_value is None else json.dumps(new_value, sort_keys=True),
                reason,
                undo_of_id,
            ),
        )
        return int(cursor.lastrowid)

    def list_audit_log(
        self,
        tournament_id: int,
        *,
        round_number: int | None = None,
        limit: int = 100,
    ) -> list[AuditRecord]:
        query = "SELECT * FROM audit_log WHERE tournament_id = ?"
        params: list[object] = [tournament_id]
        if round_number is not None:
            query += " AND round_number = ?"
            params.append(round_number)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._audit(row) for row in rows]

    def list_pairings(
        self, tournament_id: int, round_number: int | None = None
    ) -> list[PairingRecord]:
        query = "SELECT * FROM pairings WHERE tournament_id = ?"
        params: list[object] = [tournament_id]
        if round_number is not None:
            query += " AND round_number = ?"
            params.append(round_number)
        query += " ORDER BY round_number, board_number"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._pairing(row) for row in rows]

    def list_byes(
        self, tournament_id: int, round_number: int | None = None
    ) -> list[ByeRecord]:
        query = "SELECT * FROM byes WHERE tournament_id = ?"
        params: list[object] = [tournament_id]
        if round_number is not None:
            query += " AND round_number = ?"
            params.append(round_number)
        query += " ORDER BY round_number, id"
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [self._bye(row) for row in rows]

    def upsert_manual_bye(
        self,
        tournament_id: int,
        player_id: int,
        round_number: int,
        points: float,
        *,
        irrevocable: bool = False,
        reason: str | None = None,
        correction: bool = False,
    ) -> ByeRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT * FROM byes
                WHERE tournament_id = ? AND player_id = ? AND round_number = ?
                """,
                (tournament_id, player_id, round_number),
            ).fetchone()
            if existing is not None and existing["kind"] != "manual":
                raise RepositoryError(
                    "The bye conflicts with an automatic full-point bye"
                )
            old_value = (
                None
                if existing is None
                else {
                    "points": float(existing["points"]),
                    "kind": existing["kind"],
                    "irrevocable": bool(existing["irrevocable"]),
                }
            )
            if existing is None:
                cursor = connection.execute(
                    """
                    INSERT INTO byes (
                        tournament_id, player_id, round_number, points, kind,
                        requested_at, irrevocable, updated_at
                    ) VALUES (?, ?, ?, ?, 'manual', CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        tournament_id,
                        player_id,
                        round_number,
                        points,
                        int(irrevocable),
                    ),
                )
                bye_id = int(cursor.lastrowid)
            else:
                bye_id = int(existing["id"])
                connection.execute(
                    """
                    UPDATE byes
                    SET points = ?, irrevocable = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (points, int(irrevocable), bye_id),
                )

            new_value = {
                "points": float(points),
                "kind": "manual",
                "irrevocable": irrevocable,
            }
            if old_value != new_value:
                action = (
                    "bye_corrected"
                    if correction
                    else "bye_assigned"
                    if old_value is None
                    else "bye_updated"
                )
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="bye",
                    entity_id=bye_id,
                    round_number=round_number,
                    action=action,
                    old_value=old_value,
                    new_value=new_value,
                    reason=reason,
                )
                if correction:
                    self._mark_downstream_rounds(
                        connection,
                        tournament_id,
                        round_number,
                        f"A Round {round_number} bye was corrected.",
                    )
            row = connection.execute(
                "SELECT * FROM byes WHERE id = ?", (bye_id,)
            ).fetchone()
        if row is None:
            raise RepositoryError("Requested bye was not saved")
        return self._bye(row)

    def delete_manual_bye(
        self,
        tournament_id: int,
        bye_id: int,
        *,
        reason: str | None = None,
        correction: bool = False,
    ) -> CorrectionImpact:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM byes
                WHERE id = ? AND tournament_id = ? AND kind = 'manual'
                """,
                (bye_id, tournament_id),
            ).fetchone()
            if row is None:
                raise RepositoryError("Manual bye not found")
            connection.execute(
                """
                DELETE FROM byes
                WHERE id = ? AND tournament_id = ? AND kind = 'manual'
                """,
                (bye_id, tournament_id),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="bye",
                entity_id=bye_id,
                round_number=row["round_number"],
                action="bye_correction_canceled" if correction else "bye_canceled",
                old_value={
                    "player_id": row["player_id"],
                    "points": float(row["points"]),
                    "kind": row["kind"],
                    "irrevocable": bool(row["irrevocable"]),
                },
                new_value=None,
                reason=reason,
            )
            stale: list[int] = []
            protected: list[int] = []
            if correction:
                current_round = connection.execute(
                    """
                    SELECT status FROM tournament_rounds
                    WHERE tournament_id = ? AND round_number = ?
                    """,
                    (tournament_id, row["round_number"]),
                ).fetchone()
                if current_round is not None and current_round["status"] == "paired":
                    connection.execute(
                        """
                        UPDATE tournament_rounds
                        SET pairings_stale = 1,
                            stale_reason = 'A requested bye was canceled after pairing.',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE tournament_id = ? AND round_number = ?
                        """,
                        (tournament_id, row["round_number"]),
                    )
                    stale.append(int(row["round_number"]))
                impact = self._mark_downstream_rounds(
                    connection,
                    tournament_id,
                    int(row["round_number"]),
                    "An earlier bye was corrected.",
                )
                stale.extend(impact.stale_rounds)
                protected.extend(impact.protected_rounds)
        return CorrectionImpact(tuple(stale), tuple(protected))

    def player_has_pairing(
        self, tournament_id: int, player_id: int, round_number: int
    ) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM pairings
                WHERE tournament_id = ? AND round_number = ?
                  AND (white_player_id = ? OR black_player_id = ?)
                """,
                (tournament_id, round_number, player_id, player_id),
            ).fetchone()
        return row is not None

    def pairing_numbers(self, tournament_id: int) -> dict[int, int]:
        with self._connect() as connection:
            players = connection.execute(
                """
                SELECT id, registration_order FROM players
                WHERE tournament_id = ? ORDER BY registration_order
                """,
                (tournament_id,),
            ).fetchall()
            seeds = connection.execute(
                """
                SELECT player_id, seed FROM round_one_seed_order
                WHERE tournament_id = ? ORDER BY seed
                """,
                (tournament_id,),
            ).fetchall()
        if not seeds:
            return {row["id"]: row["registration_order"] for row in players}
        numbers = {row["player_id"]: row["seed"] for row in seeds}
        next_number = max(numbers.values(), default=0) + 1
        for row in players:
            if row["id"] not in numbers:
                numbers[row["id"]] = next_number
                next_number += 1
        return numbers

    def save_first_round_plan(
        self, tournament_id: int, plan: RoundOnePlan
    ) -> None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                """
                SELECT 1 FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = 1
                """,
                (tournament_id,),
            ).fetchone():
                raise RepositoryError("Round 1 has already been generated")

            connection.execute(
                """
                INSERT INTO tournament_rounds (
                    tournament_id, round_number, status, completed_at, updated_at
                ) VALUES (?, 1, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    tournament_id,
                    "paired" if plan.games else "completed",
                    None,
                ),
            )
            if not plan.games:
                connection.execute(
                    """
                    UPDATE tournament_rounds SET completed_at = CURRENT_TIMESTAMP
                    WHERE tournament_id = ? AND round_number = 1
                    """,
                    (tournament_id,),
                )
            for seed, player_id in enumerate(plan.ranked_player_ids, start=1):
                connection.execute(
                    """
                    INSERT INTO round_one_seed_order (tournament_id, player_id, seed)
                    VALUES (?, ?, ?)
                    """,
                    (tournament_id, player_id, seed),
                )
            for game in plan.games:
                connection.execute(
                    """
                    INSERT INTO pairings (
                        tournament_id, round_number, board_number,
                        white_player_id, black_player_id, updated_at
                    ) VALUES (?, 1, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        tournament_id,
                        game.board_number,
                        game.white_player_id,
                        game.black_player_id,
                    ),
                )
            if plan.automatic_bye_player_id is not None:
                cursor = connection.execute(
                    """
                    INSERT INTO byes (
                        tournament_id, player_id, round_number, points, kind,
                        requested_at, updated_at
                    ) VALUES (?, ?, 1, 1.0, 'automatic_full', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (tournament_id, plan.automatic_bye_player_id),
                )
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="bye",
                    entity_id=int(cursor.lastrowid),
                    round_number=1,
                    action="pairing_bye_allocated",
                    old_value=None,
                    new_value={
                        "player_id": plan.automatic_bye_player_id,
                        "points": 1.0,
                        "kind": "automatic_full",
                    },
                )
            connection.execute(
                """
                UPDATE tournaments
                SET current_round = MAX(current_round, 1), status = 'in_progress',
                    completed_at = NULL, final_standings_needs_review = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (tournament_id,),
            )

    def save_round_pairings(
        self,
        tournament_id: int,
        round_number: int,
        games: Sequence[PairingGame],
    ) -> None:
        """Persist director-supplied pairings without implementing a pairing algorithm."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute(
                """
                SELECT 1 FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone():
                raise RepositoryError(f"Round {round_number} has already been generated")
            connection.execute(
                """
                INSERT INTO tournament_rounds (
                    tournament_id, round_number, status, completed_at, updated_at
                ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                (
                    tournament_id,
                    round_number,
                    "paired" if games else "completed",
                    None,
                ),
            )
            if not games:
                connection.execute(
                    """
                    UPDATE tournament_rounds SET completed_at = CURRENT_TIMESTAMP
                    WHERE tournament_id = ? AND round_number = ?
                    """,
                    (tournament_id, round_number),
                )
            for game in games:
                connection.execute(
                    """
                    INSERT INTO pairings (
                        tournament_id, round_number, board_number,
                        white_player_id, black_player_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        tournament_id,
                        round_number,
                        game.board_number,
                        game.white_player_id,
                        game.black_player_id,
                    ),
                )
            connection.execute(
                """
                UPDATE tournaments
                SET current_round = MAX(current_round, ?), status = 'in_progress',
                    completed_at = NULL, final_standings_needs_review = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (round_number, tournament_id),
            )

    def save_swiss_round_plan(self, plan: SwissPairingPlan) -> None:
        """Atomically persist a director-confirmed pure-engine proposal."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            tournament = connection.execute(
                "SELECT * FROM tournaments WHERE id = ?",
                (plan.tournament_id,),
            ).fetchone()
            if tournament is None:
                raise RepositoryError("Tournament not found")
            if plan.round_number < 2 or plan.round_number > tournament["number_of_rounds"]:
                raise RepositoryError("Swiss pairing round is outside the tournament")
            if plan.round_number != tournament["current_round"] + 1:
                raise RepositoryError(
                    "Tournament advanced after the proposal was prepared; generate a new proposal"
                )
            if connection.execute(
                """
                SELECT 1 FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchone():
                raise RepositoryError(
                    f"Round {plan.round_number} has already been generated"
                )
            previous = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (plan.tournament_id, plan.round_number - 1),
            ).fetchone()
            if previous is None or previous["status"] != "completed":
                raise RepositoryError(
                    f"Round {plan.round_number - 1} is not completed"
                )
            if previous["pairings_stale"]:
                raise RepositoryError(
                    f"Round {plan.round_number - 1} requires review"
                )
            prior_rounds = connection.execute(
                """
                SELECT round_number, status, pairings_stale
                FROM tournament_rounds
                WHERE tournament_id = ? AND round_number < ?
                ORDER BY round_number
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchall()
            if len(prior_rounds) != plan.round_number - 1:
                raise RepositoryError("The tournament has a missing prior round")
            if any(
                row["status"] != "completed" or row["pairings_stale"]
                for row in prior_rounds
            ):
                raise RepositoryError(
                    "Every prior round must be completed and reviewed"
                )

            player_ids = {
                player_id
                for game in plan.games
                for player_id in (game.white_player_id, game.black_player_id)
            }
            if plan.full_point_bye_player_id is not None:
                if plan.full_point_bye_player_id in player_ids:
                    raise RepositoryError(
                        "The full-point bye recipient also has a game pairing"
                    )
                player_ids.add(plan.full_point_bye_player_id)
            if player_ids:
                placeholders = ",".join("?" for _ in player_ids)
                count = connection.execute(
                    f"""
                    SELECT COUNT(*) FROM players
                    WHERE tournament_id = ? AND active = 1
                      AND id IN ({placeholders})
                    """,
                    (plan.tournament_id, *player_ids),
                ).fetchone()[0]
                if count != len(player_ids):
                    raise RepositoryError(
                        "The proposal contains an inactive or foreign player"
                    )

            status = "paired" if plan.games else "completed"
            connection.execute(
                """
                INSERT INTO tournament_rounds (
                    tournament_id, round_number, status, completed_at, updated_at
                ) VALUES (?, ?, ?, CASE WHEN ? = 'completed' THEN CURRENT_TIMESTAMP END,
                          CURRENT_TIMESTAMP)
                """,
                (
                    plan.tournament_id,
                    plan.round_number,
                    status,
                    status,
                ),
            )
            for game in plan.games:
                connection.execute(
                    """
                    INSERT INTO pairings (
                        tournament_id, round_number, board_number,
                        white_player_id, black_player_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        plan.tournament_id,
                        plan.round_number,
                        game.board_number,
                        game.white_player_id,
                        game.black_player_id,
                    ),
                )

            bye_id: int | None = None
            if plan.full_point_bye_player_id is not None:
                cursor = connection.execute(
                    """
                    INSERT INTO byes (
                        tournament_id, player_id, round_number, points, kind,
                        requested_at, updated_at
                    ) VALUES (?, ?, ?, 1.0, 'automatic_full',
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (
                        plan.tournament_id,
                        plan.full_point_bye_player_id,
                        plan.round_number,
                    ),
                )
                bye_id = int(cursor.lastrowid)
                self._insert_audit(
                    connection,
                    tournament_id=plan.tournament_id,
                    entity_type="bye",
                    entity_id=bye_id,
                    round_number=plan.round_number,
                    action="pairing_bye_allocated",
                    old_value=None,
                    new_value={
                        "player_id": plan.full_point_bye_player_id,
                        "points": 1.0,
                        "kind": "automatic_full",
                    },
                )

            connection.execute(
                """
                UPDATE tournaments
                SET current_round = ?, status = 'in_progress', completed_at = NULL,
                    final_standings_needs_review = 0,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (plan.round_number, plan.tournament_id),
            )
            self._insert_audit(
                connection,
                tournament_id=plan.tournament_id,
                entity_type="round",
                entity_id=None,
                round_number=plan.round_number,
                action="swiss_pairings_generated",
                old_value=None,
                new_value={
                    "games": [
                        {
                            "board_number": game.board_number,
                            "white_player_id": game.white_player_id,
                            "black_player_id": game.black_player_id,
                            "white_score": game.white_score,
                            "black_score": game.black_score,
                            "score_difference": game.score_difference,
                            "explanation": game.explanation,
                        }
                        for game in plan.games
                    ],
                    "full_point_bye_player_id": plan.full_point_bye_player_id,
                    "bye_id": bye_id,
                    "search_mode": plan.search_mode,
                    "pairing_policy": plan.pairing_policy,
                    "maximum_score_difference": plan.maximum_score_difference,
                    "total_score_difference": plan.total_score_difference,
                    "cost": list(plan.cost),
                    "requires_director_review": plan.requires_director_review,
                    "diagnostics": [
                        {
                            "level": diagnostic.level,
                            "code": diagnostic.code,
                            "message": diagnostic.message,
                            "player_ids": list(diagnostic.player_ids),
                        }
                        for diagnostic in plan.diagnostics
                    ],
                },
                reason="Director-confirmed later-round Swiss proposal",
            )

    @staticmethod
    def _mark_downstream_rounds(
        connection: sqlite3.Connection,
        tournament_id: int,
        after_round: int,
        reason: str,
    ) -> CorrectionImpact:
        rows = connection.execute(
            """
            SELECT round_number, status FROM tournament_rounds
            WHERE tournament_id = ? AND round_number > ?
            ORDER BY round_number
            """,
            (tournament_id, after_round),
        ).fetchall()
        stale: list[int] = []
        protected: list[int] = []
        for row in rows:
            if row["status"] == "paired":
                connection.execute(
                    """
                    UPDATE tournament_rounds
                    SET pairings_stale = 1, stale_reason = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE tournament_id = ? AND round_number = ?
                    """,
                    (reason, tournament_id, row["round_number"]),
                )
                stale.append(row["round_number"])
            else:
                protected.append(row["round_number"])
        return CorrectionImpact(tuple(stale), tuple(protected))

    def start_round(self, tournament_id: int, round_number: int) -> RoundRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if row is None:
                raise RepositoryError(f"Round {round_number} has not been paired")
            if row["pairings_stale"]:
                raise RepositoryError(
                    "Review or replace the potentially outdated pairings before starting this round"
                )
            if row["status"] != "paired":
                raise RepositoryError(
                    f"Round {round_number} cannot be started from {row['status']} status"
                )
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = 'in_progress', started_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="round",
                entity_id=None,
                round_number=round_number,
                action="round_started",
                old_value={"status": "paired"},
                new_value={"status": "in_progress"},
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(updated)

    def reopen_round(
        self, tournament_id: int, round_number: int, reason: str
    ) -> RoundRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if row is None:
                raise RepositoryError(f"Round {round_number} has not been paired")
            if row["status"] != "completed":
                raise RepositoryError(
                    f"Only a completed round can be reopened; round {round_number} is {row['status']}"
                )
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = 'reopened', reopened_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="round",
                entity_id=None,
                round_number=round_number,
                action="round_reopened",
                old_value={"status": "completed"},
                new_value={"status": "reopened"},
                reason=reason,
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(updated)

    def complete_reopened_round(
        self, tournament_id: int, round_number: int, reason: str
    ) -> RoundRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if row is None or row["status"] != "reopened":
                raise RepositoryError("Only a reopened round can be completed")
            pending = connection.execute(
                """
                SELECT COUNT(*) FROM pairings
                WHERE tournament_id = ? AND round_number = ? AND result = 'pending'
                """,
                (tournament_id, round_number),
            ).fetchone()[0]
            if pending:
                raise RepositoryError(
                    f"Round {round_number} still has {pending} pending result(s)"
                )
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = 'completed', completed_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="round",
                entity_id=None,
                round_number=round_number,
                action="round_correction_completed",
                old_value={"status": "reopened"},
                new_value={"status": "completed"},
                reason=reason,
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(updated)

    def update_pairing_results(
        self,
        tournament_id: int,
        results: Iterable[
            tuple[int, str]
            | tuple[int, str, str]
            | tuple[int, str, str, bool]
        ],
        *,
        reason: str | None = None,
    ) -> CorrectionImpact:
        normalized: list[tuple[int, str, str, bool]] = []
        for item in results:
            if len(item) == 2:
                pairing_id, result = item
                normalized.append((pairing_id, result, "played", False))
            elif len(item) == 3:
                pairing_id, result, result_type = item
                normalized.append((pairing_id, result, result_type, False))
            else:
                pairing_id, result, result_type, played_before_forfeit = item
                normalized.append(
                    (
                        pairing_id,
                        result,
                        result_type,
                        bool(played_before_forfeit),
                    )
                )
        if any(
            played_before_forfeit
            and (result_type != "forfeit" or result == "pending")
            for _, result, result_type, played_before_forfeit in normalized
        ):
            raise RepositoryError(
                "Only a completed forfeit may be marked as played before forfeiture."
            )
        if not normalized:
            return CorrectionImpact()
        pairing_ids = [item[0] for item in normalized]
        if len(pairing_ids) != len(set(pairing_ids)):
            raise RepositoryError(
                "Each pairing may be updated only once in a single save."
            )

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            placeholders = ",".join("?" for _ in normalized)
            rows = connection.execute(
                f"""
                SELECT * FROM pairings
                WHERE tournament_id = ? AND id IN ({placeholders})
                """,
                (tournament_id, *(item[0] for item in normalized)),
            ).fetchall()
            if len(rows) != len(normalized):
                found = {row["id"] for row in rows}
                missing = next(item[0] for item in normalized if item[0] not in found)
                raise RepositoryError(f"Pairing {missing} not found")
            round_numbers = {row["round_number"] for row in rows}
            if len(round_numbers) != 1:
                raise RepositoryError("Results must be saved one round at a time")
            round_number = round_numbers.pop()
            round_row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if round_row is None:
                raise RepositoryError(f"Round {round_number} not found")
            if round_row["status"] == "completed":
                raise RepositoryError(
                    f"Round {round_number} is completed; reopen it before changing results"
                )
            if round_row["pairings_stale"]:
                raise RepositoryError(
                    "Review or replace the potentially outdated pairings before entering results"
                )

            by_id = {row["id"]: row for row in rows}
            reopened = round_row["status"] == "reopened"
            correction = reopened
            changed = False
            for pairing_id, result, result_type, played_before_forfeit in normalized:
                row = by_id[pairing_id]
                if (
                    row["result"] == result
                    and row["result_type"] == result_type
                    and bool(row["played_before_forfeit"])
                    == played_before_forfeit
                ):
                    continue
                changed = True
                is_correction = row["result"] != "pending" or reopened
                correction = correction or is_correction
                old_value = {
                    "result": row["result"],
                    "result_type": row["result_type"],
                    "played_before_forfeit": bool(
                        row["played_before_forfeit"]
                    ),
                }
                new_value = {
                    "result": result,
                    "result_type": result_type,
                    "played_before_forfeit": played_before_forfeit,
                }
                connection.execute(
                    """
                    UPDATE pairings
                    SET result = ?, result_type = ?, played_before_forfeit = ?,
                        original_result = CASE
                            WHEN original_result IS NULL AND ? <> 'pending' THEN ?
                            ELSE original_result
                        END,
                        original_result_type = CASE
                            WHEN original_result_type IS NULL AND ? <> 'pending' THEN ?
                            ELSE original_result_type
                        END,
                        original_played_before_forfeit = CASE
                            WHEN original_played_before_forfeit IS NULL
                                 AND ? <> 'pending' THEN ?
                            ELSE original_played_before_forfeit
                        END,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND tournament_id = ?
                    """,
                    (
                        result,
                        result_type,
                        int(played_before_forfeit),
                        result,
                        result,
                        result,
                        result_type,
                        result,
                        int(played_before_forfeit),
                        pairing_id,
                        tournament_id,
                    ),
                )
                self._insert_audit(
                    connection,
                    tournament_id=tournament_id,
                    entity_type="pairing",
                    entity_id=pairing_id,
                    round_number=round_number,
                    action="result_corrected" if is_correction else "result_recorded",
                    old_value=old_value,
                    new_value=new_value,
                    reason=reason,
                )

            pending = connection.execute(
                """
                SELECT COUNT(*) FROM pairings
                WHERE tournament_id = ? AND round_number = ? AND result = 'pending'
                """,
                (tournament_id, round_number),
            ).fetchone()[0]
            nonpending = connection.execute(
                """
                SELECT COUNT(*) FROM pairings
                WHERE tournament_id = ? AND round_number = ? AND result <> 'pending'
                """,
                (tournament_id, round_number),
            ).fetchone()[0]
            if pending == 0:
                new_status = "completed"
            elif round_row["status"] == "reopened":
                new_status = "reopened"
            elif nonpending:
                new_status = "in_progress"
            else:
                new_status = "paired"
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = ?,
                    started_at = CASE
                        WHEN ? > 0 THEN COALESCE(started_at, CURRENT_TIMESTAMP)
                        ELSE started_at
                    END,
                    completed_at = CASE
                        WHEN ? = 'completed' THEN CURRENT_TIMESTAMP
                        ELSE NULL
                    END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (new_status, nonpending, new_status, tournament_id, round_number),
            )
            impact = CorrectionImpact()
            if changed and correction:
                impact = self._mark_downstream_rounds(
                    connection,
                    tournament_id,
                    round_number,
                    f"Round {round_number} results were corrected.",
                )
        return impact

    def acknowledge_stale_pairings(
        self, tournament_id: int, round_number: int, reason: str
    ) -> RoundRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if row is None or not row["pairings_stale"]:
                raise RepositoryError("This round has no outdated-pairing warning")
            if row["status"] != "paired":
                raise RepositoryError("Started or completed pairings are preserved")
            connection.execute(
                """
                UPDATE tournament_rounds
                SET pairings_stale = 0, stale_reason = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="round",
                entity_id=None,
                round_number=round_number,
                action="existing_pairings_kept",
                old_value={"pairings_stale": True},
                new_value={"pairings_stale": False},
                reason=reason,
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(updated)

    def replace_round_pairings(
        self,
        tournament_id: int,
        round_number: int,
        games: Sequence[PairingGame],
        *,
        reason: str,
    ) -> RoundRecord:
        """Replace only unstarted pairings; the caller must confirm the action."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            round_row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
            if round_row is None:
                raise RepositoryError(f"Round {round_number} has not been paired")
            if round_row["status"] != "paired":
                raise RepositoryError(
                    "Pairings cannot be replaced after a round has started"
                )
            current = connection.execute(
                """
                SELECT * FROM pairings
                WHERE tournament_id = ? AND round_number = ?
                ORDER BY board_number
                """,
                (tournament_id, round_number),
            ).fetchall()
            if any(row["result"] != "pending" for row in current):
                raise RepositoryError(
                    "Pairings with recorded results cannot be replaced"
                )
            old_value = [
                {
                    "id": row["id"],
                    "board_number": row["board_number"],
                    "white_player_id": row["white_player_id"],
                    "black_player_id": row["black_player_id"],
                }
                for row in current
            ]
            connection.execute(
                "DELETE FROM pairings WHERE tournament_id = ? AND round_number = ?",
                (tournament_id, round_number),
            )
            new_value: list[dict[str, int]] = []
            for game in games:
                cursor = connection.execute(
                    """
                    INSERT INTO pairings (
                        tournament_id, round_number, board_number,
                        white_player_id, black_player_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        tournament_id,
                        round_number,
                        game.board_number,
                        game.white_player_id,
                        game.black_player_id,
                    ),
                )
                new_value.append(
                    {
                        "id": int(cursor.lastrowid),
                        "board_number": game.board_number,
                        "white_player_id": game.white_player_id,
                        "black_player_id": game.black_player_id,
                    }
                )
            connection.execute(
                """
                UPDATE tournament_rounds
                SET pairings_stale = 0, stale_reason = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="round_pairings",
                entity_id=None,
                round_number=round_number,
                action="pairings_replaced",
                old_value=old_value,
                new_value=new_value,
                reason=reason,
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (tournament_id, round_number),
            ).fetchone()
        return self._round(updated)

    def replace_swiss_round_plan(
        self,
        plan: SwissPairingPlan,
        *,
        reason: str,
    ) -> RoundRecord:
        """Atomically replace a confirmed, unstarted round with a fresh engine plan."""

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            round_row = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchone()
            if round_row is None:
                raise RepositoryError(
                    f"Round {plan.round_number} has not been paired"
                )
            if round_row["status"] != "paired":
                raise RepositoryError(
                    "Pairings cannot be regenerated after a round has started"
                )
            current_games = connection.execute(
                """
                SELECT * FROM pairings
                WHERE tournament_id = ? AND round_number = ?
                ORDER BY board_number
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchall()
            if any(row["result"] != "pending" for row in current_games):
                raise RepositoryError(
                    "Pairings with recorded results cannot be regenerated"
                )

            proposed_ids = [
                player_id
                for game in plan.games
                for player_id in (game.white_player_id, game.black_player_id)
            ]
            if plan.full_point_bye_player_id is not None:
                proposed_ids.append(plan.full_point_bye_player_id)
            if len(proposed_ids) != len(set(proposed_ids)):
                raise RepositoryError(
                    "A regenerated plan assigns a player more than once"
                )
            if proposed_ids:
                placeholders = ",".join("?" for _ in proposed_ids)
                active_count = connection.execute(
                    f"""
                    SELECT COUNT(*) FROM players
                    WHERE tournament_id = ? AND active = 1
                      AND id IN ({placeholders})
                    """,
                    (plan.tournament_id, *proposed_ids),
                ).fetchone()[0]
                if active_count != len(proposed_ids):
                    raise RepositoryError(
                        "The regenerated plan contains an inactive or foreign player"
                    )

            old_automatic_bye = connection.execute(
                """
                SELECT * FROM byes
                WHERE tournament_id = ? AND round_number = ?
                  AND kind = 'automatic_full'
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchone()
            old_value = {
                "games": [
                    {
                        "id": row["id"],
                        "board_number": row["board_number"],
                        "white_player_id": row["white_player_id"],
                        "black_player_id": row["black_player_id"],
                    }
                    for row in current_games
                ],
                "automatic_bye": (
                    {
                        "id": old_automatic_bye["id"],
                        "player_id": old_automatic_bye["player_id"],
                    }
                    if old_automatic_bye is not None
                    else None
                ),
            }

            connection.execute(
                "DELETE FROM pairings WHERE tournament_id = ? AND round_number = ?",
                (plan.tournament_id, plan.round_number),
            )
            connection.execute(
                """
                DELETE FROM byes
                WHERE tournament_id = ? AND round_number = ?
                  AND kind = 'automatic_full'
                """,
                (plan.tournament_id, plan.round_number),
            )

            new_games: list[dict[str, object]] = []
            for game in plan.games:
                cursor = connection.execute(
                    """
                    INSERT INTO pairings (
                        tournament_id, round_number, board_number,
                        white_player_id, black_player_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (
                        plan.tournament_id,
                        plan.round_number,
                        game.board_number,
                        game.white_player_id,
                        game.black_player_id,
                    ),
                )
                new_games.append(
                    {
                        "id": int(cursor.lastrowid),
                        "board_number": game.board_number,
                        "white_player_id": game.white_player_id,
                        "black_player_id": game.black_player_id,
                        "white_score": game.white_score,
                        "black_score": game.black_score,
                        "score_difference": game.score_difference,
                        "explanation": game.explanation,
                    }
                )

            new_bye: dict[str, int] | None = None
            if plan.full_point_bye_player_id is not None:
                cursor = connection.execute(
                    """
                    INSERT INTO byes (
                        tournament_id, player_id, round_number, points, kind,
                        requested_at, updated_at
                    ) VALUES (?, ?, ?, 1.0, 'automatic_full',
                              CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
                    """,
                    (
                        plan.tournament_id,
                        plan.full_point_bye_player_id,
                        plan.round_number,
                    ),
                )
                new_bye = {
                    "id": int(cursor.lastrowid),
                    "player_id": plan.full_point_bye_player_id,
                }

            connection.execute(
                """
                UPDATE tournament_rounds
                SET pairings_stale = 0, stale_reason = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (plan.tournament_id, plan.round_number),
            )
            self._insert_audit(
                connection,
                tournament_id=plan.tournament_id,
                entity_type="round_pairings",
                entity_id=None,
                round_number=plan.round_number,
                action="swiss_pairings_regenerated",
                old_value=old_value,
                new_value={
                    "games": new_games,
                    "automatic_bye": new_bye,
                    "pairing_policy": plan.pairing_policy,
                    "maximum_score_difference": plan.maximum_score_difference,
                    "total_score_difference": plan.total_score_difference,
                    "search_mode": plan.search_mode,
                    "cost": list(plan.cost),
                },
                reason=reason,
            )
            updated = connection.execute(
                """
                SELECT * FROM tournament_rounds
                WHERE tournament_id = ? AND round_number = ?
                """,
                (plan.tournament_id, plan.round_number),
            ).fetchone()
        return self._round(updated)

    def undo_result_correction(
        self, tournament_id: int, audit_id: int, reason: str
    ) -> CorrectionImpact:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            audit = connection.execute(
                """
                SELECT * FROM audit_log
                WHERE id = ? AND tournament_id = ?
                  AND action = 'result_corrected' AND undone_at IS NULL
                """,
                (audit_id, tournament_id),
            ).fetchone()
            if audit is None:
                raise RepositoryError("Correction is not available to undo")
            newer = connection.execute(
                """
                SELECT 1 FROM audit_log
                WHERE tournament_id = ? AND entity_type = 'pairing'
                  AND entity_id = ? AND id > ?
                """,
                (tournament_id, audit["entity_id"], audit_id),
            ).fetchone()
            if newer:
                raise RepositoryError(
                    "Only the most recent correction for a game can be undone"
                )
            old_value = json.loads(audit["old_value"])
            new_value = json.loads(audit["new_value"])
            old_value.setdefault("played_before_forfeit", False)
            new_value.setdefault("played_before_forfeit", False)
            pairing = connection.execute(
                "SELECT * FROM pairings WHERE id = ? AND tournament_id = ?",
                (audit["entity_id"], tournament_id),
            ).fetchone()
            if pairing is None or {
                "result": pairing["result"],
                "result_type": pairing["result_type"],
                "played_before_forfeit": bool(
                    pairing["played_before_forfeit"]
                ),
            } != new_value:
                raise RepositoryError("The game has changed since this correction")
            connection.execute(
                """
                UPDATE pairings
                SET result = ?, result_type = ?, played_before_forfeit = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    old_value["result"],
                    old_value["result_type"],
                    int(old_value.get("played_before_forfeit", False)),
                    audit["entity_id"],
                ),
            )
            undo_id = self._insert_audit(
                connection,
                tournament_id=tournament_id,
                entity_type="pairing",
                entity_id=audit["entity_id"],
                round_number=audit["round_number"],
                action="result_correction_undone",
                old_value=new_value,
                new_value=old_value,
                reason=reason,
                undo_of_id=audit_id,
            )
            connection.execute(
                "UPDATE audit_log SET undone_at = CURRENT_TIMESTAMP WHERE id = ?",
                (audit_id,),
            )
            pending = connection.execute(
                """
                SELECT COUNT(*) FROM pairings
                WHERE tournament_id = ? AND round_number = ? AND result = 'pending'
                """,
                (tournament_id, audit["round_number"]),
            ).fetchone()[0]
            connection.execute(
                """
                UPDATE tournament_rounds
                SET status = ?, completed_at = CASE WHEN ? = 0 THEN CURRENT_TIMESTAMP ELSE NULL END,
                    updated_at = CURRENT_TIMESTAMP
                WHERE tournament_id = ? AND round_number = ?
                """,
                (
                    "completed" if pending == 0 else "reopened",
                    pending,
                    tournament_id,
                    audit["round_number"],
                ),
            )
            impact = self._mark_downstream_rounds(
                connection,
                tournament_id,
                audit["round_number"],
                f"A Round {audit['round_number']} result correction was undone (audit {undo_id}).",
            )
        return impact

