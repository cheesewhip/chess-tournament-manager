# Database schema

Tournament Desk stores each event in SQLite. The default file is
`data/tournaments.db`; tests always create isolated temporary databases.
`PRAGMA foreign_keys` is enabled for every connection, and multi-step writes
use transactions so a failed operation rolls back as a unit.

Schema changes are additive migrations selected by `PRAGMA user_version` in
`tournament/database.py`. Opening an older database applies the migration in a
transaction and does not recreate or delete the existing event tables.

## Tables

### `tournaments`

One row per event. The integer `id` is the stable event identifier. The row
stores the name, configured round count, first-board color choice, highest
generated round, timestamps, later-round pairing policy, and the event-wide
half-point-bye policy. It also stores the persisted tournament lifecycle
(`setup`, `in_progress`, or `completed`), completion timestamp, and whether a
reopened event's final standings need review. The policy column and its legacy values are retained to
avoid rebuilding existing SQLite tables. At the application boundary,
`uscf_standard` and `club_closer_scores` both normalize to `score_first`; newly
created tournaments and every future proposal use **Score-First Swiss**. Saved
rounds and results are not regenerated during that compatibility migration.

- maximum half-point requests per player;
- rounds in which half-point byes are allowed;
- optional request deadline;
- rounds whose half-point requests are irrevocable.

Allowed and irrevocable round sets are JSON arrays. Reducing the event's round
count removes policy entries beyond the new final round in the same transaction.

### `players`

The stable integer `id` identifies a registration. `tournament_id` owns the
row. Names, rating or unrated status, optional US Chess ID, original
registration order, and active/withdrawn status are stored here.

The database enforces one US Chess ID and one registration-order value per
tournament. The service adds case-insensitive duplicate-registration checks.
Withdrawal changes `active`; it does not delete the player or prior history.

### `tournament_rounds`

The composite key `(tournament_id, round_number)` is the stable round
identifier. A round records its lifecycle status (`paired`, `in_progress`,
`completed`, or `reopened`), timestamps, and whether unstarted pairings became
potentially stale after an earlier correction.

### `pairings`

Each game has a stable integer `id`, event and round ownership, board number,
stable White and Black player IDs, current result, and result type. Supported
result values are pending, White win, draw, and Black win. `result_type`
distinguishes a played result from an unplayed forfeit result.

`played_before_forfeit` distinguishes a forfeit recorded after moves were made
from a wholly unplayed forfeit, following Rule 28P's distinction between an
unplayed `F` result and a game in which both players made moves. It defaults to
false for all legacy records.
Color verification and games-played totals count a forfeit only when this flag
is true. The corresponding original-value field preserves the first recorded
classification for corrections and undo.

`original_result`, `original_result_type`, and
`original_played_before_forfeit` retain the first recorded value; later edits
change only the current fields. Unique constraints and triggers prevent
duplicate boards, duplicate player assignments, cross-event players, and
game/bye conflicts within a round.

### `byes`

Each assignment has a stable integer `id`, player and event ownership, round,
points, and kind. `manual` represents requested zero- or half-point byes;
`automatic_full` represents a pairing-allocated one-point bye. Request time and
irrevocable status are retained. A unique constraint allows only one bye for a
player in a round, while triggers prevent a simultaneous game assignment.

### `round_one_seed_order`

This table fixes each player's pairing number when round one is generated.
The key is `(tournament_id, player_id)` and each seed is unique within the
event. Editing a name or rating later does not renumber the wall chart.

### `audit_log`

The stable integer `id` orders durable workflow events. Rows identify the
affected entity and round and store JSON snapshots of old and new values, a
reason, timestamp, and optional undo relationship. Result and bye corrections,
round reopening, withdrawals, pairing-review decisions, director-confirmed
Swiss generation (including its diagnostics), and reset operations are
audited. Tournament completion and reopening are also audited, including a
snapshot of the displayed final standings at completion. A director-confirmed
restart intentionally replaces the active database's old audit history with a
single restart record. The automatic pre-reset SQLite backup retains the full
earlier audit history and every event record.

### Pre-reset SQLite backups

Restart and full reset first create a consistent full-database snapshot under
the database file's sibling `backups/` directory. The snapshot is produced by
SQLite's online backup API and must pass `PRAGMA integrity_check` before the
reset transaction begins. The reset result and its new audit record expose the
exact backup path. A failed reset rolls back the active database; a completed
backup remains available for recovery.

## Transaction and correction guarantees

- Roster imports and multi-player edits either all commit or all roll back.
- Round creation, all games, an automatic full-point bye, and the generation
  audit record (including the Score-First objective values) commit together.
- Result corrections, audit entries, round status, and downstream stale flags
  commit together.
- Replacing unstarted pairings is transactional, audited, requires an explicit
  service-layer confirmation, and refuses any non-pending game.
- Started or completed downstream games are never automatically regenerated.
- Tournament completion rechecks the final-round number, every round status,
  stale flags, and pending results inside the same write transaction that sets
  the durable `completed` state and inserts its audit record.
- A completed event is read-only through the service. Reopening changes only
  lifecycle metadata and adds an audit entry; games, byes, pairings, colors,
  and results are preserved.
- Reset/restart operations are transactional and require explicit confirmation
  in the service layer. Both paths create and validate a recoverable SQLite
  backup before mutating the active event.

SQLite constraints are the final integrity boundary; `TournamentService`
provides the user-facing validation and error messages before persistence.
