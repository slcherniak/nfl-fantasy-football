"""Draft grades compare each pick to what his positional draft slot scored."""

import pandas as pd
import pytest

from src.metrics.draft import grade_picks, steals_and_busts


@pytest.fixture
def picks():
    rows = [
        # overall, round, player, position, points
        (1, 1, "RB1 bust", "RB", 40.0),      # drafted RB1
        (2, 1, "WR1", "WR", 150.0),          # drafted WR1
        (3, 2, "RB2", "RB", 180.0),          # drafted RB2
        (4, 4, "QB1", "QB", 250.0),          # drafted QB1
        (5, 5, "QB2 late", "QB", 260.0),     # drafted QB2
        (6, 7, "RB3 late", "RB", 200.0),     # drafted RB3
        (7, 9, "WR2 late", "WR", 90.0),      # drafted WR2
    ]
    return pd.DataFrame(rows, columns=["overall", "round", "player", "position", "points"])


@pytest.fixture
def season():
    # Every scorer this season, including undrafted waiver adds.
    rows = [
        ("RB", 200.0), ("RB", 180.0), ("RB", 120.0), ("RB", 40.0),   # 120 = waiver RB
        ("WR", 150.0), ("WR", 100.0), ("WR", 90.0),                  # 100 = waiver WR
        ("QB", 260.0), ("QB", 250.0),
    ]
    return pd.DataFrame(rows, columns=["position", "points"])


def test_slot_expectation(picks, season):
    g = grade_picks(picks, season).set_index("player")
    # RB pool 200, 180, 120, 40: RB1 slot expects 200, RB2 180, RB3 120
    assert g.loc["RB1 bust", "draft_rank"] == 1
    assert g.loc["RB1 bust", "expected"] == 200.0
    assert g.loc["RB1 bust", "value"] == -160.0
    assert g.loc["RB1 bust", "finish_rank"] == 4
    assert g.loc["RB2", "value"] == 0.0
    assert g.loc["RB3 late", "expected"] == 120.0
    assert g.loc["RB3 late", "value"] == 80.0
    assert g.loc["RB3 late", "finish_rank"] == 1
    # WR pool 150, 100, 90: WR2 slot expects 100
    assert g.loc["WR2 late", "value"] == -10.0
    assert g.loc["WR2 late", "finish_rank"] == 3
    # QB pool 260, 250: QB1 slot expects 260, QB2 250
    assert g.loc["QB1", "value"] == -10.0
    assert g.loc["QB2 late", "value"] == 10.0


def test_steals_and_busts(picks, season):
    steals, busts = steals_and_busts(grade_picks(picks, season))
    # The late QB's 260 is the most raw points of any steal candidate, but
    # he only beat his QB2 slot by 10; the late RB beat his RB3 slot by 80.
    assert list(steals["player"]) == ["RB3 late", "QB2 late"]
    assert list(steals["value"]) == [80.0, 10.0]
    # Busts: the RB1 who finished RB4 (-160), then QB1 (-10, round 4).
    # RB2 matched his slot (0) and isn't a bust.
    assert list(busts["player"]) == ["RB1 bust", "QB1"]


def test_slot_past_pool_expects_zero(picks, season):
    extra = pd.concat([picks, pd.DataFrame([
        {"overall": 8, "round": 10, "player": "RB4", "position": "RB", "points": 0.0},
        {"overall": 9, "round": 11, "player": "RB5", "position": "RB", "points": 5.0},
    ])], ignore_index=True)
    g = grade_picks(extra, season).set_index("player")
    assert g.loc["RB4", "expected"] == 40.0    # 4th-best RB
    assert g.loc["RB5", "expected"] == 0.0     # past the end of the pool
    assert g.loc["RB5", "value"] == 5.0


def test_ties_fall_back_to_draft_order(picks, season):
    # QB2 late at 330 tops the QB pool: 330 - 250 (QB2 slot) = +80, tying RB3 late.
    picks.loc[picks["player"] == "QB2 late", "points"] = 330.0
    season.loc[season["points"] == 260.0, "points"] = 330.0
    steals, _ = steals_and_busts(grade_picks(picks, season))
    assert list(steals["value"])[:2] == [80.0, 80.0]
    assert list(steals["player"])[:2] == ["QB2 late", "RB3 late"]   # overall 5 before 6
