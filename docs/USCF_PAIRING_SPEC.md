# US Chess Swiss pairing specification

## Authority and scope

This document is the implementation contract for Tournament Desk's multi-round
pairing engine. The authority for the US Chess rules referenced by the engine is
the US Chess Federation, *Official Rules of Chess*, 7th Edition, free chapters
revised January 1, 2026, Chapter 2:

<https://new.uschess.org/sites/default/files/media/documents/us-chess-rule-book-online-2026.pdf>

Tournament Desk now uses one application policy, **Score-First Swiss**, for all
later-round proposals. It is a deliberate local variation: before applying the
implemented Rules 27--29 preferences, it lexicographically minimizes (1) the
largest score difference in any game and then (2) the sum of all score
differences. It must not be described as an officially verified US Chess
pairing method. Round 1 continues to use the separate Rule 28J-style
top-half/bottom-half procedure.

The status labels used below are:

- **Implemented**: represented in the pure engine and covered by automated tests.
- **Partially supported**: the standard case is automated, while named
  exceptions or director judgments remain diagnosed rather than inferred.
- **Planned**: required for broader compliance but not yet safely automated.
- **Unsupported**: an announced variation or exceptional procedure that the
  engine deliberately refuses to infer.

“Mandatory” below means the normal rule must be followed unless the rulebook
itself supplies an exception. “Preference” means the director should optimize
for it after higher-priority requirements. “Director exception” means the
software may diagnose or represent the situation, but must not silently select
the variation.

## Rule 27A priority order

Rule 27A orders the basic principles. When all cannot be satisfied, the earlier
principle normally controls, subject to the color exceptions cross-referenced
by the rulebook.

| Priority | Requirement | Classification | Status |
| --- | --- | --- | --- |
| 27A1 | Avoid a second meeting | Mandatory, highest priority | **Implemented.** Previously played opponents are prohibited. An earlier unplayed forfeit is tracked separately and does not prohibit a later pairing. An unavoidable repeat is available only through an explicit setting and produces a director-review warning. |
| 27A2 | Pair equal scores whenever possible | High-priority preference | **Partially supported through the Score-First variation.** The complete proposal first minimizes its maximum score gap and then its total gap. This strongly favors equal/near scores, but is not identical to every Rule 29D floater preference. |
| 27A3 | Pair the upper half against the lower half | Normal score-group structure | **Implemented as a later tie-break.** After the two whole-round score objectives, the engine establishes the natural/legal pairing and evaluates transpositions and boundary interchanges using the implemented 80/200-point arithmetic. |
| 27A4 | Equalize colors and normally avoid three of one color in succession | Strong color preference with stated exceptions | **Implemented.** The engine minimizes severe imbalance and three-color sequences and reports any unavoidable violation. |
| 27A5 | Alternate colors | Preference after equalization | **Implemented.** Alternation is evaluated after color-count equalization. |

Rules 29E5f, 29E5f1, and 29E5h can alter the usual relationship between
ratings, group structure, and colors. The engine does not enable those
variations by implication.

## Score groups and ordering

Rules 29A and 29B define a score group as all players with the same score. The
normal process works from the highest score group downward. Tournament rank is
score first; within one score group it follows the fixed pairing-number order
established under Rule 28A (normally derived from rating before Round 1).

Tournament Desk orders players by:

1. score, descending;
2. fixed pairing number;
3. stable player ID as a final defensive tie breaker (valid inputs have unique
   pairing numbers).

Fixed pairing numbers retain the randomized equal-rating/unrated ordering made
before Round 1. Late-entry renumbering and director-assigned pairing ratings
under Rules 28B–28E are **planned**.

Status: **Implemented** for registered players with fixed pairing numbers.

## Upper-half/lower-half pairing

Under 29C1, an even score group is divided by rank and paired upper half against
lower half in consecutive order. That natural map is the starting point and the
lowest-cost result. A different opponent in the other half is a transposition;
a same-half pairing is treated as an interchange and diagnosed.

Status: **Implemented** as a tie-break after the two Score-First objectives,
including deterministic transpositions and interchanges when needed for a
complete legal matching or color correction. Standard comparisons under
29E5a–e are implemented; flexible multi-switch judgments under 29E5c remain
director-reviewed.

## Repeat opponents

Rule 27A1 normally prohibits a second meeting. A pairing from an unplayed
nonappearance forfeit may be repeated. When the number of rounds makes a repeat
mathematically unavoidable, the director must minimize further repeats.

- Played games populate `played_opponents` and are prohibited.
- Unplayed forfeits populate `unplayed_opponents` and remain pairable.
- The default engine fails rather than inventing a repeat.
- `allow_repeat_if_unavoidable` is an explicit director setting. Any resulting
  repeat is a warning and requires review before persistence.

Status: **Implemented** for these cases. Reentry identity exceptions under 28S
are **unsupported** until reentry records are modeled.

## Odd score groups and floaters

Rules 29D and 29D1 normally drop the lowest-rated rated player from an odd
group to the highest-ranked compatible player in the next lower group. A
different floater or opponent is tried when the remainder cannot be paired,
when opponents have already met, or when color consequences are unacceptable.
Rule 29D2 can prefer one player dropping multiple groups to several players
dropping. Score-First Swiss intentionally places its maximum-gap and total-gap
objectives ahead of that standard floater-count preference.

The engine performs one global, deterministic matching search. It compares
complete proposals by maximum score difference, then total score difference,
and only then applies the implemented score-group, floater, rating,
transposition/interchange, and color rules. Backtracking can select a different
floater when the natural choice would leave no complete pairing. Every
cross-score pairing is reported.

Every proposal includes each game's score difference and a Score-First
explanation for cross-score pairings. A difference greater than 0.5 points
produces an informational review diagnostic; it is not automatically classified
as illegal because Rule 29D2 can prefer one player dropping multiple groups over
several separate floaters.

Status: **Partially supported.** Published 29D/29E examples remain regression
tests for the subordinate US Chess tie-break logic. A Score-First result may
nevertheless differ from a standard 29D2 choice when reducing the worst or
total score gap requires more floaters. The special procedures for unfinished
games and multiple restricted/team pairings are **planned**.

## Score-First whole-round objective

For a complete proposal `P`, let each game's score gap be the absolute
difference between the two players' pre-round scores. The engine minimizes this
tuple lexicographically:

1. `max(gap)` across all games in `P`;
2. `sum(gap)` across all games in `P`;
3. the implemented US Chess score-group, natural-half, rating-switch,
   transposition/interchange, and floater preferences where applicable;
4. the implemented color-equalization and alternation priorities, together
   with the Rule 29E switch comparisons that couple colors to rating changes;
5. a stable pairing-number/player-ID signature for deterministic output.

The first component is aggregated with `max`, not addition. Thus a proposal
with gaps `0.5, 0.5, 0.5` beats one with `0.0, 0.0, 1.0`, even though the
latter has a smaller total. The optimizer searches the entire field and never
commits Board 1 greedily.

Eligibility, scheduled byes, inactive status, explicit restricted pairs, and
played-opponent repeats are hard constraints. If no complete legal matching
exists, generation fails with a conflict instead of weakening one of those
constraints. A repeat can be considered only through the existing explicit
director-exception setting, which is not exposed as a normal UI choice.

A pairing more than 0.5 points apart receives an informational warning. Such a
gap means no complete proposal with a smaller maximum was found under the
supplied hard constraints; it is not labeled illegal automatically.

## Due colors and color allocation

Rules 29E1, 29E3, and 29E4 provide the model:

- Byes and unplayed forfeits contribute no color.
- An unplayed forfeit contributes no color. A game explicitly recorded as
  having moves by both players before a forfeit is treated as played under Rule
  28P and contributes its assigned color; legacy forfeit records default to
  unplayed.
- A player with unequal White/Black counts is due the color that equalizes them.
- With equal counts, the player is due the opposite of the most recent played
  color.
- A player with no played color is due neither color.
- Equalization is evaluated before alternation.

When both opponents are due the same color, the engine compares current
imbalance, the latest round in which their color histories differed, and then
tournament rank. It evaluates both orientations for every candidate game.

Status: **Implemented** and tested. Variations 29E4a–d are **unsupported** unless
they become explicit tournament settings.

The Standings tab derives history from the same authoritative game records used
to construct pairing inputs, and shares the engine's due-color calculation. It
separately shows actual totals and pending-pairing projections and
diagnoses an imbalance of two, a three-color series, or an upcoming assignment
opposite the computed due color. These are review warnings because Rules 29E5
and announced variations can justify exceptions.

## Transpositions, interchanges, and backtracking

Rule 29C2 permits transpositions to avoid repeats and improve colors, and an
interchange between the boundary of the two halves when needed. Rule 29E5
normally limits color-motivated switches by rating difference and prefers an
adequate transposition over an interchange.

The engine is not greedy. It first finds the natural legal pairing without
color-motivated switches; this baseline already accounts for repeat and hard
restriction adjustments. Each proposed color switch is then measured against
that baseline:

- an equivalent transposition uses the smaller of its two rating changes
  (29E5c);
- an interchange uses the boundary switch relevant to the resulting pairing
  (29E5d);
- switches used only to maximize due colors are limited to 80 points (29E5a);
- switches needed to reduce a two-or-more color imbalance are limited to 200
  points (29E5b);
- an adequate transposition at or below 80 points precedes any interchange;
  above 80 points, the smaller otherwise-permitted switch controls (29E5e);
- a switch involving an unrated player is exempt from these rating limits
  (29E5g).

This behavior is tested at the exact 80/81 and 200/201 boundaries and against
29E5e Examples 1–2 and 29E7 Examples 2 and 5, including colors. The explicit
`allow_rating_limit_exception` setting permits the flexible judgment described
in 29E5c, but every selected excess is a director-review warning. Variation
29E5h is not silently enabled.

Status: **Implemented** for standard single and equivalent transposition/
interchange comparisons. **Partially supported** for complex compound switches:
the exact search applies the same baseline arithmetic deterministically, but
the rulebook expressly permits director flexibility and not every larger-group
case has been independently verified. The complete procedural Look Ahead
method in 29E6 is therefore not claimed as fully supported.

### Search complexity

At or below the configured exact-search limit (20 players by default), the
memoized perfect-matching search has exponential worst-case time
`O(n² · 2ⁿ)` and memory `O(2ⁿ)`. It minimizes the complete lexicographic rule
cost, not just the next board. Above that limit, deterministic
most-constrained-first backtracking has worst-case `O((n-1)!!)` time but is
stopped by a configured node limit. It evaluates all reachable memoized states
within that limit and returns the global optimum only after exhausting the
search. If the limit is reached, the engine reports the conflict instead of
returning an unproved or greedy proposal. Both modes are deterministic for
identical immutable inputs.

## Full-point byes (Rule 28L)

For an odd eligible field, the engine selects from the lowest score group that
contains a player eligible under 28L3; it does not jump to a higher score group
merely to find a rated player. Within that group it applies this hierarchy:

1. exclude prior full-point-bye recipients and unplayed-forfeit winners;
2. avoid players with a taken or committed half-point bye while another player
   in that score group remains eligible under 28L4;
3. lowest-rated rated player;
4. unrated player marked `pending_rating`;
5. an unrated player whose category is unknown, with mandatory review;
6. unrated `new_player` fallback.

The immutable engine model now distinguishes `pending_rating`, `new_player`,
and `unknown`. The current registration database stores only general unrated
status, so service-generated proposals treat that subtype as unknown and
require confirmation rather than silently assuming eligibility.

Candidate order is tested together with pairability: if the nominal recipient
would make the remainder impossible to pair without a prohibited repeat, the
engine tries the next eligible candidate and explains the deviation.

Status: **Implemented** for 28L2 category order, 28L3/28L4 history, and
pairability. **Partially supported** for 28L5: a new-player bye in a four-round
event is flagged because moving up a score group depends on prize chances and
director judgment. Variation 28L2a, permanent house players, cross-round/
cross-section alternatives, and prize-contender judgments are **unsupported**.

## Optional variations and exceptions

The following are not silently activated:

- accelerated pairings (28R);
- late entrants and reentries (28K, 28S);
- family, club, team, and requested non-pairs (28N, 28T), except that explicit
  hard restricted pairs can be supplied to the pure engine;
- 28L2a higher-rated bye for color improvement;
- 29E4a–d color-priority variations;
- 29E5b1, 29E5f1, and 29E5h variations;
- class pairings (29I);
- pairing around unfinished or unreported games (28Q, 29F, 29H);
- withdrawal laddering or changes after a round has begun (29G).

These are **planned** or **unsupported** as indicated because many require
advance announcement or a director judgment that cannot be inferred from the
stored tournament record.

## Persistence boundary

The pairing engine is pure: it reads immutable input and returns an immutable
proposal with diagnostics. It imports neither SQLite nor Streamlit. The service
layer derives history, requires completed prior results, and recomputes the
proposal immediately before an explicitly confirmed commit. The repository
then stores the round, games, any automatic full-point bye, and audit record in
one transaction. Existing in-progress or completed pairings are never replaced
by this generation path.

Confirmed later-round generation records the Score-First policy, objective
values, and diagnostics in the audit log. Existing databases retain their
legacy policy column for migration compatibility, but legacy values normalize
to Score-First in the domain model and there is no mode selector. Saved games
and results are never rewritten merely because the application default
changed.

An already generated round can be regenerated only while its lifecycle state
is `paired` and every result is still pending. The UI requires a fresh preview,
a reason, and explicit confirmation. Replacement is transactional and audited;
started, completed, or reopened rounds are rejected and preserved.
