"""Exact-value tests for lineup what-ifs on a hand-computed 4-team league.

W1: A 100 l. B 104 (by 4) | C 90 d. D 80
W2: A 95 l. C 99 (by 4)   | D 75 d. B 70
Actual: C 2-0 (189) · B 1-1 (174) · D 1-1 (155) · A 0-2 (195)
Two playoff spots, one bye: field {C, B}, bye C.
"""

import pandas as pd
import pytest

from src.metrics import lineup_whatif as lw
from tests.test_metrics import make_row

FLEX = {"W/R/T": ["WR", "RB", "TE"]}
NON_START = ("BN", "IR")
SLOTS = {"WR": 1, "RB": 1, "TE": 1}


def _p(week, team, name, pos, slot, pts):
    return {"week": week, "team_key": team, "player_key": name, "player_name": name,
            "position": pos, "eligible_positions": pos, "slot": slot, "points": pts}


@pytest.fixture
def league():
    m = pd.DataFrame([
        make_row(1, "A", "B", 100, 104, "L"), make_row(1, "B", "A", 104, 100, "W"),
        make_row(1, "C", "D", 90, 80, "W"), make_row(1, "D", "C", 80, 90, "L"),
        make_row(2, "A", "C", 95, 99, "L"), make_row(2, "C", "A", 99, 95, "W"),
        make_row(2, "D", "B", 75, 70, "W"), make_row(2, "B", "D", 70, 75, "L"),
    ])
    rosters = pd.DataFrame([
        # A wk1: one swap (+5) beats the 4-point margin; the bench RB can't
        # play WR and scores less than the starting RB.
        _p(1, "A", "A-WR", "WR", "WR", 10), _p(1, "A", "A-RB", "RB", "RB", 20),
        _p(1, "A", "A-benchWR", "WR", "BN", 15), _p(1, "A", "A-benchRB", "RB", "BN", 12),
        # A wk2: +3 and +2 alone fall short of 4; together they win.
        _p(2, "A", "W1", "WR", "WR", 4), _p(2, "A", "R1", "RB", "RB", 4),
        _p(2, "A", "X", "WR", "BN", 7), _p(2, "A", "Y", "RB", "BN", 6),
        # D wk2 (a win): +20 on the bench, enough to pass B on points for.
        _p(2, "D", "T1", "TE", "TE", 1), _p(2, "D", "T2", "TE", "BN", 21),
    ])
    return lw.lineup_whatifs(m, rosters, SLOTS, FLEX, NON_START, num_playoff=2, num_byes=1)


def test_seeds(league):
    assert league["seeds"] == ["C", "B", "D", "A"]


def test_single_swap_flip(league):
    f = next(x for x in league["flips"] if x["week"] == 1)
    assert (f["key"], f["opp"], f["margin"], f["gain"]) == ("A", "B", 4.0, 5.0)
    assert [(s["benched"], s["started"]) for s in f["swaps"]] == [("A-benchWR", "A-WR")]
    # A 1-1 (200) takes the 2 seed; B 0-2 drops to 4th; D stays 3rd (not listed)
    assert f["impact"] == "field"
    assert f["moves"] == [{"key": "A", "from": 4, "to": 2}, {"key": "B", "from": 2, "to": 4}]


def test_two_swap_flip(league):
    f = next(x for x in league["flips"] if x["week"] == 2)
    assert f["gain"] == 5.0
    assert {s["benched"] for s in f["swaps"]} == {"X", "Y"}
    # everyone 1-1: A 200, C 189, B 174, D 155
    assert f["impact"] == "field"
    assert f["moves"] == [{"key": "A", "from": 4, "to": 1}, {"key": "C", "from": 1, "to": 2},
                          {"key": "B", "from": 2, "to": 3}]


def test_unfixable_losses_absent(league):
    # B's week-2 and D's week-1 losses have no usable swaps.
    assert [(f["week"], f["key"]) for f in league["flips"]] == [(1, "A"), (2, "A")]


def test_points_for_tiebreak(league):
    (t,) = league["tiebreak"]
    assert (t["key"], t["over"], t["gap"]) == ("D", "B", 19.0)
    assert [(s["week"], s["benched"], s["gain"]) for s in t["swaps"]] == [(2, "T2", 20.0)]


def test_perfect_lineups(league):
    p = {r["key"]: r for r in league["perfect"]}
    assert p["A"]["actual"] == {"w": 0, "l": 2, "t": 0}
    assert p["A"]["perfect"] == {"w": 2, "l": 0, "t": 0}
    assert (p["A"]["perfectSeed"], p["A"]["benchPts"], p["A"]["fixable"]) == (1, 10.0, 2)
    # D's +20 comes in a win: same record, but 175 PF passes B's 174
    assert p["D"]["perfect"] == p["D"]["actual"] == {"w": 1, "l": 1, "t": 0}
    assert p["D"]["perfectSeed"] == 2
    assert p["C"]["perfectSeed"] == 1 and p["B"]["perfectSeed"] == 2


def test_beneficiaries(league):
    b = {x["key"]: x for x in league["beneficiaries"]}
    assert set(b) == {"B", "C"}
    # B kept a week-1 win A could have taken: without it 0-2, 4th, out of the field
    assert (b["B"]["record"], b["B"]["without"]) == ({"w": 1, "l": 1, "t": 0}, {"w": 0, "l": 2, "t": 0})
    assert (b["B"]["seed"], b["B"]["seedWithout"], b["B"]["spot"], b["B"]["bye"]) == (2, 4, 1, 0)
    assert [(g["week"], g["opp"], g["margin"]) for g in b["B"]["games"]] == [(1, "A", 4.0)]
    # C kept a week-2 win: without it 1-1 and the 2 seed, so the bye was at stake
    assert (b["C"]["seedWithout"], b["C"]["spot"], b["C"]["bye"]) == (2, 0, 1)


def test_everyone_perfect(league):
    # A 2-0 (205), C 1-1 (189), D 1-1 (175), B 0-2 (174)
    assert league["allPerfect"] == ["A", "C", "D", "B"]


def test_smallest_fix_prefers_smallest_single_swap():
    sw = [{"benched": "a", "started": "x", "gain": 9.0},
          {"benched": "b", "started": "y", "gain": 6.0},
          {"benched": "c", "started": "z", "gain": 1.0}]
    assert lw.smallest_fix(sw, 5.0) == [sw[1]]
    # a pair may not reuse a player
    assert lw.smallest_fix([{"benched": "a", "started": "x", "gain": 3.0},
                            {"benched": "a", "started": "y", "gain": 3.0}], 5.0) is None


def test_blank_starter_takes_the_official_remainder():
    """One blank starter on a 100-point official score whose other starter
    has 60: the blank is 40, so a 30-point bench player is no upgrade."""
    m = pd.DataFrame([make_row(1, "A", "B", 100, 90, "W"), make_row(1, "B", "A", 90, 100, "L")])
    r = pd.DataFrame([_p(1, "A", "QB1", "WR", "WR", float("nan")), _p(1, "A", "R", "RB", "RB", 60),
                      _p(1, "A", "QB2", "WR", "BN", 30)])
    fixed = lw.reconcile(r, m, NON_START)
    assert fixed.loc[fixed["player_name"] == "QB1", "points"].item() == pytest.approx(40.0)
    out = lw.lineup_whatifs(m, r, SLOTS, FLEX, NON_START, num_playoff=1, num_byes=1)
    assert {p["key"]: p["benchPts"] for p in out["perfect"]}["A"] == 0.0
