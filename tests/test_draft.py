"""Draft grades are relative to the player's position, not raw points."""

import pandas as pd
import pytest

from src.metrics.draft import grade_picks, steals_and_busts


@pytest.fixture
def picks():
    rows = [
        # overall, round, player, position, points
        (1, 1, "RB early bust", "RB", 40.0),
        (2, 1, "WR early", "WR", 150.0),
        (3, 2, "QB early", "QB", 250.0),
        (4, 3, "RB early ok", "RB", 120.0),
        (5, 3, "WR early bust", "WR", 100.0),
        (6, 8, "QB late", "QB", 230.0),
        (7, 9, "RB late", "RB", 100.0),
        (8, 10, "WR late", "WR", 140.0),
        (9, 11, "QB late 2", "QB", 200.0),
        (10, 12, "WR late 2", "WR", 60.0),
        (11, 13, "TE late", "TE", 90.0),
        (12, 14, "RB late 2", "RB", 135.0),
    ]
    return pd.DataFrame(rows, columns=["overall", "round", "player", "position", "points"])


def test_position_medians(picks):
    g = grade_picks(picks).set_index("player")
    # QB 250/230/200 → 230; RB 40/120/100/135 → 110; WR 150/100/140/60 → 120
    assert g.loc["QB late", "pos_median"] == 230.0
    assert g.loc["QB late", "vs_median"] == 0.0
    assert g.loc["RB late", "pos_median"] == 110.0
    assert g.loc["RB late 2", "vs_median"] == 25.0
    assert g.loc["WR late", "vs_median"] == 20.0
    assert g.loc["RB early bust", "vs_median"] == -70.0
    assert g.loc["TE late", "vs_median"] == 0.0     # only TE is his own median


def test_qb_needs_to_beat_qbs(picks):
    steals, busts = steals_and_busts(grade_picks(picks))
    # Raw points would crown the 230- and 200-pt late QBs; against the QB
    # median they are 0 and -30, so neither is a steal.
    assert list(steals["player"]) == ["RB late 2", "WR late"]
    assert list(steals["vs_median"]) == [25.0, 20.0]
    # Only picks below their position median are busts; RB early ok (+10)
    # and the +20 / +30 early picks are not.
    assert list(busts["player"]) == ["RB early bust", "WR early bust"]
    assert list(busts["vs_median"]) == [-70.0, -20.0]


def test_ties_fall_back_to_draft_order(picks):
    # RB late 2 at 130: RB median stays 110, so both late picks are +20.
    picks.loc[picks["player"] == "RB late 2", "points"] = 130.0
    steals, _ = steals_and_busts(grade_picks(picks))
    assert list(steals["vs_median"]) == [20.0, 20.0]
    assert list(steals["player"]) == ["WR late", "RB late 2"]   # overall 8 before 12


def test_missing_position_uses_overall_median(picks):
    picks.loc[picks["player"] == "TE late", "position"] = None
    g = grade_picks(picks).set_index("player")
    assert g.loc["TE late", "pos_median"] == picks["points"].median()
