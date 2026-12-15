"""Exact-value tests for src/bracket.py on a hand-built 7-team league."""

import math

import pandas as pd
import pytest

from src.bracket import build_bracket, seed_order, win_prob


def games(rows):
    """rows: (week, a, b, pa, pb) -> both sides, with results."""
    out = []
    for week, a, b, pa, pb in rows:
        ra = "T" if pa == pb else ("W" if pa > pb else "L")
        rb = {"W": "L", "L": "W", "T": "T"}[ra]
        out.append({"week": week, "team_key": a, "opp_key": b, "points_for": pa, "points_against": pb, "result": ra, "is_complete": 1})
        out.append({"week": week, "team_key": b, "opp_key": a, "points_for": pb, "points_against": pa, "result": rb, "is_complete": 1})
    return pd.DataFrame(out)


# Records after 2 weeks (X is a filler opponent whose rows are dropped):
#   A 2-0 (PF 240)  B 2-0 (PF 220)  C 1-0-1 (PF 200) -> 1.5 wins
#   D 1-1 (PF 230)  E 1-1 (PF 210)  F 0-1-1 (PF 180) -> 0.5 wins  G 0-2 (PF 150)
REGULAR = games([
    (1, "A", "D", 120, 110), (1, "B", "E", 100, 90), (1, "C", "F", 100, 100), (1, "G", "X", 70, 80),
    (2, "A", "G", 120, 80), (2, "B", "X", 120, 60), (2, "D", "X", 120.5, 60), (2, "C", "X", 100, 60),
    (2, "E", "F", 120, 80),
])
REGULAR = REGULAR[REGULAR.team_key != "X"].reset_index(drop=True)


def test_seed_order_wins_then_points_for():
    order = seed_order(REGULAR)
    # D 1-1 (PF 230.5) and E 1-1 (PF 210): D ahead on points for
    assert order == ["A", "B", "C", "D", "E", "F", "G"]


def test_win_prob_exact():
    assert win_prob(100, 10, 100, 10) == 0.5
    # mean gap equal to the combined spread -> Phi(1)
    assert win_prob(110, 6, 100, 8) == pytest.approx(0.5 * (1 + math.erf(1 / math.sqrt(2))), abs=1e-12)
    assert win_prob(110, 6, 100, 8) + win_prob(100, 8, 110, 6) == pytest.approx(1.0)
    assert win_prob(101, 0, 100, 0) == 1.0 and win_prob(100, 0, 100, 0) == 0.5


def test_bracket_slots_and_odds_before_any_playoff_game():
    b = build_bracket(REGULAR, None, complete=False, num_sims=4000, random_seed=1)
    assert b["status"] == "projected"
    r1, r2, fin = (r["games"] for r in b["rounds"])
    assert [(g["a"], g["b"]) for g in r1] == [("D", "E"), ("C", "F")]   # 4v5, 3v6
    assert [(g["a"], g["b"]) for g in r2] == [("A", None), ("B", None)]  # byes wait for winners
    assert fin[0]["a"] is None and fin[0]["b"] is None
    # D: 110, 120.5 -> mu 115.25, sd 5.25 ; E: 90, 120 -> mu 105, sd 15
    assert r1[0]["pA"] == round(win_prob(115.25, 5.25, 105, 15), 3)
    assert b["odds"]["A"]["semis"] == 1.0 and b["odds"]["B"]["semis"] == 1.0
    assert sum(o["title"] for o in b["odds"].values()) == pytest.approx(1.0, abs=0.002)
    assert "G" not in b["odds"]


def test_results_carry_forward_and_fix_odds():
    playoffs = games([(15, "D", "E", 90, 130), (15, "C", "F", 140, 100)])
    b = build_bracket(REGULAR, playoffs, num_sims=4000, random_seed=1)
    r1, r2, fin = (r["games"] for r in b["rounds"])
    assert r1[0]["winner"] == "E" and r1[0]["score"] == [90.0, 130.0]
    assert [(g["a"], g["b"]) for g in r2] == [("A", "E"), ("B", "C")]
    assert b["odds"]["D"] == {"semis": 0.0, "final": 0.0, "title": 0.0}
    assert b["odds"]["E"]["semis"] == 1.0 and b["odds"]["C"]["semis"] == 1.0

    played = games([(15, "D", "E", 90, 130), (15, "C", "F", 140, 100),
                    (16, "A", "E", 100, 110), (16, "B", "C", 120, 90), (17, "E", "B", 101, 99)])
    done = build_bracket(REGULAR, played, num_sims=500, random_seed=1)
    assert done["champion"] == "E"
    assert done["rounds"][2]["games"][0]["score"] == [101.0, 99.0]
    assert done["odds"]["E"]["title"] == 1.0 and done["odds"]["B"]["final"] == 1.0 and done["odds"]["A"]["final"] == 0.0


def test_season_pot_goes_to_the_top_record_only_when_the_season_is_done():
    from src.webdash import apply_season_pot
    rows = [{"key": "6", "winnings": 160}, {"key": "8", "winnings": 80}, {"key": "1", "winnings": 0}]
    apply_season_pot(rows, 300, season_done=False)
    assert [r["winnings"] for r in rows] == [160, 80, 0] and all(r["seasonPot"] == 0 for r in rows)
    rows = [{"key": "6", "winnings": 160}, {"key": "8", "winnings": 80}, {"key": "1", "winnings": 0}]
    apply_season_pot(rows, 300, season_done=True)
    assert rows[0] == {"key": "6", "winnings": 460, "weeklyWinnings": 160, "seasonPot": 300}
    assert rows[1]["winnings"] == 80 and rows[1]["seasonPot"] == 0


def _twelve_team_league():
    """12 teams, one week each vs a filler, scores 200..90 so seeds follow letters."""
    keys = list("ABCDEFGHIJKL")
    rows = [(1, k, "X", 200 - 10 * i, 50) for i, k in enumerate(keys)]
    rows += [(2, k, "X", 200 - 10 * i + (5 if i % 2 else -5), 50) for i, k in enumerate(keys)]
    df = games(rows)
    return df[df.team_key != "X"].reset_index(drop=True)


def test_sacko_bracket_slots_and_odds():
    from src.bracket import build_sacko
    reg = _twelve_team_league()
    s = build_sacko(reg, None, num_sims=4000, random_seed=2)
    assert [x["key"] for x in s["seeds"]] == list("GHIJKL")          # seeds 7..12
    r15, r16, r17 = (r["games"] for r in s["rounds"])
    assert [(g["a"], g["b"]) for g in r15] == [("I", "L"), ("J", "K")]  # 9v12, 10v11
    assert (r16[0]["a"], r16[0]["b"]) == (None, None)                 # Sacko game waits for losers
    assert (r16[1]["a"], r16[2]["a"]) == ("H", "G")                   # 8 and 7 seeds wait for winners
    assert s["sackoOdds"]["G"] == 0.0 and s["sackoOdds"]["H"] == 0.0
    assert sum(s["sackoOdds"].values()) == pytest.approx(1.0, abs=1e-9)
    assert s["sackoOdds"]["L"] > s["sackoOdds"]["I"]                  # the 12 seed is likeliest

    played = games([(15, "I", "L", 120, 90), (15, "J", "K", 80, 100), (16, "L", "J", 70, 95)])
    done = build_sacko(reg, played, num_sims=500, random_seed=2)
    r16 = done["rounds"][1]["games"]
    assert (r16[0]["a"], r16[0]["b"]) == ("L", "J")                   # losers meet
    assert (r16[1]["b"], r16[2]["b"]) == ("I", "K")                   # winners advance
    assert done["sacko"] == "L" and done["sackoOdds"]["L"] == 1.0


def test_prize_pool_champion_takes_the_remainder():
    from src.bracket import prize_pool
    p = prize_pool(200, 12, 40, 14, 200, 200)
    assert p["pool"] == 2400 and p["weeklyTotal"] == 560
    assert p["champion"] == 1440 and p["unallocated"] == 0
    with pytest.raises(ValueError):
        prize_pool(100, 12, 40, 14, 400, 300)
