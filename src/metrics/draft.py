"""Draft report card: grade every pick against what its draft slot implied.

Each pick has a positional draft rank (Saquon taken 6th among RBs = RB6).
The expected points for that slot are what the 6th-best RB actually scored
this season, so every position is judged on its own scale: a late QB has to
outscore the QBs ranked where he was drafted, not running backs.

  value = player's points − points of the player who finished at his
          positional draft rank

A steal (round 5+) beat his slot by the most; a bust (rounds 1–4) fell
furthest short of it.
"""

from __future__ import annotations

import pandas as pd

STEAL_MIN_ROUND = 5
BUST_MAX_ROUND = 4


def grade_picks(picks: pd.DataFrame, season: pd.DataFrame) -> pd.DataFrame:
    """Grade picks against their positional draft slot.

    `picks`: overall, round, position, points (one row per draft pick).
    `season`: position, points for every player who scored this season
    (drafted or not), used for finish ranks and slot expectations.

    Adds `draft_rank` (order taken within position), `finish_rank`,
    `expected` (points of the player finishing at draft_rank; 0 past the
    end of the pool) and `value` (points − expected).
    """
    out = picks.copy()
    out["draft_rank"] = out.groupby("position", dropna=False)["overall"].rank(method="first").astype(int)
    pools = {
        pos: grp.sort_values(ascending=False).reset_index(drop=True)
        for pos, grp in season.groupby("position")["points"]
    }
    empty = pd.Series(dtype=float)
    out["expected"] = [
        float(pools.get(pos, empty).get(rank - 1, 0.0))
        for pos, rank in zip(out["position"], out["draft_rank"])
    ]
    out["finish_rank"] = [
        int((pools.get(pos, empty) > pts).sum()) + 1
        for pos, pts in zip(out["position"], out["points"])
    ]
    out["value"] = out["points"] - out["expected"]
    return out


def steals_and_busts(graded: pd.DataFrame, n: int = 5) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Top-n steals (round 5+, beat their slot) and busts (rounds 1–4,
    fell short of it) by `value`. Ties go to the earlier overall pick."""
    by = ["value", "overall"]
    late = graded[(graded["round"] >= STEAL_MIN_ROUND) & (graded["value"] > 0)]
    early = graded[(graded["round"] <= BUST_MAX_ROUND) & (graded["value"] < 0)]
    steals = late.sort_values(by, ascending=[False, True]).head(n)
    busts = early.sort_values(by, ascending=[True, True]).head(n)
    return steals, busts
