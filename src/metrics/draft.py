"""Draft report card: grade every pick against its own position.

Raw season points crown late-round QBs as "steals" simply because QBs
outscore everyone. Instead each pick is measured against the median drafted
player at the same position: a steal is a late pick who beat his position's
typical draftee by the most points, a bust an early pick who fell furthest
short of it.
"""

from __future__ import annotations

import pandas as pd

STEAL_MIN_ROUND = 8
BUST_MAX_ROUND = 3


def grade_picks(picks: pd.DataFrame) -> pd.DataFrame:
    """Add `pos_median` and `vs_median` (points minus pos_median).

    Expects columns `position` and `points`. Picks with no position are
    graded against the median of all picks.
    """
    out = picks.copy()
    pos = out["position"].fillna("?")
    out["pos_median"] = out.groupby(pos)["points"].transform("median")
    out.loc[out["position"].isna(), "pos_median"] = out["points"].median()
    out["vs_median"] = out["points"] - out["pos_median"]
    return out


def steals_and_busts(graded: pd.DataFrame, n: int = 5) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Top-n late-round steals and early-round busts by `vs_median`.

    A steal must beat his position median and a bust must fall short of it,
    so an early pick who merely matched the median is not called a bust.
    Ties are broken by draft slot (earlier overall pick first) so re-runs
    never reorder the lists.
    """
    by = ["vs_median", "overall"]
    late = graded[(graded["round"] >= STEAL_MIN_ROUND) & (graded["vs_median"] > 0)]
    early = graded[(graded["round"] <= BUST_MAX_ROUND) & (graded["vs_median"] < 0)]
    steals = late.sort_values(by, ascending=[False, True]).head(n)
    busts = early.sort_values(by, ascending=[True, True]).head(n)
    return steals, busts
