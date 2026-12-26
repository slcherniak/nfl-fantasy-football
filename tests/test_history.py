"""League history: parsers on fixture HTML and exact all-time metrics on a
hand-computed two-season, four-manager fixture.

Team keys are reshuffled between seasons on purpose: everything must follow
the manager, not the team slot.
"""

import pandas as pd
import pytest
from bs4 import BeautifulSoup

from src import history as H
from src.metrics import history as M


def g(week, a, b, pa_, pb_, kind="regular"):
    ra = "T" if pa_ == pb_ else ("W" if pa_ > pb_ else "L")
    rb = {"W": "L", "L": "W", "T": "T"}[ra]
    return [
        {"week": week, "team_key": a, "opp_key": b, "pf": pa_, "pa": pb_, "result": ra, "type": kind},
        {"week": week, "team_key": b, "opp_key": a, "pf": pb_, "pa": pa_, "result": rb, "type": kind},
    ]


def team(key, mid, rank, playoffs, w, l, t, pf, name=None):
    return {"team_key": key, "manager_id": mid, "manager": mid.upper(), "team": name or f"{mid}-{key}",
            "final_rank": rank, "made_playoffs": playoffs, "wins": w, "losses": l, "ties": t,
            "pf": pf, "pa": 0.0, "moves": 0}


@pytest.fixture
def hist():
    s2024 = {
        "league_id": "1", "reg_weeks": 2,
        "teams": [team("1", "a", 1, True, 1, 1, 0, 210.0), team("2", "b", 3, False, 0, 1, 1, 185.0),
                  team("3", "c", 2, True, 2, 0, 0, 200.0), team("4", "d", 4, False, 0, 1, 1, 165.0)],
        "games": g(1, "1", "2", 100, 90) + g(1, "3", "4", 80, 70)
               + g(2, "1", "3", 110, 120) + g(2, "2", "4", 95, 95)
               + g(3, "1", "3", 105, 99, "playoff") + g(3, "2", "4", 60, 130, "consolation"),
        "draft": [],
    }
    # 2025: slots reshuffled — key 1 is now b, 2 is a, 3 is d, 4 is c.
    s2025 = {
        "league_id": "2", "reg_weeks": 2,
        "teams": [team("1", "b", 1, True, 2, 0, 0, 250.0), team("2", "a", 2, True, 0, 2, 0, 188.0),
                  team("3", "d", 3, False, 1, 1, 0, 155.0), team("4", "c", 4, False, 1, 1, 0, 163.5)],
        "games": g(1, "1", "2", 120, 100) + g(1, "3", "4", 85, 75)
               + g(2, "1", "3", 130, 70) + g(2, "2", "4", 88, 88.5)
               + g(3, "1", "2", 100, 90, "playoff") + g(3, "3", "4", 50, 40, "consolation"),
        "draft": [],
    }
    return {"seasons": {"2024": s2024, "2025": s2025}, "current": None}


@pytest.fixture
def frames(hist):
    return M.games_frame(hist), M.teams_frame(hist)


def test_games_follow_the_manager(frames):
    games, _ = frames
    row = games[(games["season"] == 2025) & (games["week"] == 1) & (games["team_key"] == "1")].iloc[0]
    assert (row["mid"], row["opp_mid"]) == ("b", "a")


def test_manager_table_exact(frames):
    games, teams = frames
    t = M.manager_table(games, teams).set_index("mid")
    assert list(t.index) == ["a", "b", "c", "d"]          # titles, finals, win %
    a, b, c, d = (t.loc[k] for k in "abcd")
    assert (a["wins"], a["losses"], a["ties"]) == (1, 3, 0)
    assert a["ppg"] == pytest.approx(398 / 4)
    assert a["ap_wins"] == 8.0
    assert a["ap_pct"] == pytest.approx((1 + 2 / 3 + 2 / 3 + 1 / 3) / 4)
    assert a["luck"] == pytest.approx(1 - (1 + 2 / 3 + 2 / 3 + 1 / 3))
    assert (a["titles"], a["finals"], a["playoffs"], a["best_finish"]) == (1, 2, 2, 1)
    assert a["avg_finish"] == 1.5
    assert (b["wins"], b["losses"], b["ties"]) == (2, 1, 1)
    assert b["win_pct"] == pytest.approx(2.5 / 4)
    assert b["luck"] == pytest.approx(2.5 - (2 / 3 + 1 / 6 + 1 + 1))
    assert b["weekly_highs"] == 2.0
    assert c["luck"] == pytest.approx(3 - 2.0)
    assert (c["last_place"], d["last_place"]) == (1, 1)
    assert d["ap_wins"] == 1.5
    assert d["avg_finish"] == 3.5


def test_consolation_games_do_not_count(frames):
    games, teams = frames
    t = M.manager_table(games, teams).set_index("mid")
    assert t.loc["d", "pf"] == 70 + 95 + 85 + 70        # the 130 consolation score is out
    h2h = M.head_to_head(games)
    assert ("b", "d") in h2h and h2h[("b", "d")] == {"w": 1, "l": 0, "t": 1}


def test_head_to_head_includes_playoffs(frames):
    h2h = M.head_to_head(frames[0])
    assert h2h[("a", "b")] == {"w": 1, "l": 2, "t": 0}  # 2024 W, 2025 L + playoff L
    assert h2h[("b", "a")] == {"w": 2, "l": 1, "t": 0}
    assert h2h[("a", "c")] == {"w": 1, "l": 2, "t": 0}
    assert h2h[("c", "d")] == {"w": 1, "l": 1, "t": 0}


def test_record_book_exact(frames):
    games, teams = frames
    recs = {r["label"]: r for r in M.record_book(games, teams)}
    assert (recs["Highest score"]["value"], recs["Highest score"]["mid"], recs["Highest score"]["season"]) == (130, "b", 2025)
    assert (recs["Lowest score"]["mid"], recs["Lowest score"]["season"], recs["Lowest score"]["week"]) == ("d", 2024, 1)
    assert (recs["Biggest blowout"]["value"], recs["Biggest blowout"]["mid"]) == (60, "b")
    assert (recs["Closest win"]["value"], recs["Closest win"]["mid"]) == (0.5, "c")
    assert (recs["Highest score in a loss"]["value"], recs["Highest score in a loss"]["mid"]) == (110, "a")
    assert (recs["Lowest score in a win"]["value"], recs["Lowest score in a win"]["mid"]) == (80, "c")
    assert (recs["Best season scoring"]["value"], recs["Best season scoring"]["mid"]) == (125, "b")
    assert (recs["Worst season scoring"]["value"], recs["Worst season scoring"]["mid"]) == (77.5, "d")
    assert (recs["Longest win streak"]["value"], recs["Longest win streak"]["mid"], recs["Longest win streak"]["season"]) == (2, "c", 2024)
    assert (recs["Highest playoff score"]["value"], recs["Highest playoff score"]["mid"]) == (105, "a")


def test_season_summary(frames):
    games, teams = frames
    s = {r["season"]: r for r in M.season_summary(teams, games)}
    assert s[2024]["champion"]["mid"] == "a" and s[2024]["runner_up"]["mid"] == "c"
    assert s[2024]["best_record"]["mid"] == "c"
    assert s[2024]["points_leader"]["mid"] == "a" and s[2024]["points_leader"]["pf"] == 210.0
    assert s[2024]["last"]["mid"] == "d"
    assert s[2024]["final_score"] == (105.0, 99.0)
    assert s[2025]["champion"]["mid"] == "b" and s[2025]["last"]["mid"] == "c"
    assert s[2025]["final_score"] == (100.0, 90.0)


def test_live_season_joins_by_manager(hist):
    hist["current"] = {"season": 2026, "league_id": "9",
                       "teams": {"7": {"team": "New A", "manager": "Al", "manager_id": "a"},
                                 "8": {"team": "New B", "manager": "Bo", "manager_id": "b"}}}
    live = pd.DataFrame([
        {"week": 1, "team_key": "7", "opp_key": "8", "points_for": 140.0, "points_against": 60.0, "result": "W"},
        {"week": 1, "team_key": "8", "opp_key": "7", "points_for": 60.0, "points_against": 140.0, "result": "L"},
    ])
    games = M.games_frame(hist, live)
    row = games[games["season"] == 2026].set_index("team_key").loc["7"]
    assert (row["mid"], row["opp_mid"], row["type"]) == ("a", "b", "regular")
    assert M.manager_names(hist)["a"] == "Al"
    recs = {r["label"]: r for r in M.record_book(games, M.teams_frame(hist))}
    assert (recs["Highest score"]["value"], recs["Highest score"]["season"]) == (140, 2026)
    # An unfinished season never counts as a full season.
    assert recs["Best season scoring"]["season"] == 2025


# --- parsers ---------------------------------------------------------------

TEAMS_HTML = """
<table><tbody>
<tr class="team-2"><td><a href="/2023/f1/551131/2"><img src="x.jpg"/></a>
<a href="https://football.fantasysports.yahoo.com/2023/f1/551131/2">Camp Gator</a></td>
<td class="user-id"><span class="user-id"><a href="https://profiles.sports.yahoo.com/profile/abc123">Nico De Ruiter</a></span></td>
<td>someone@example.com</td><td>$3</td></tr>
<tr class="team-1"><td><a href="https://football.fantasysports.yahoo.com/2023/f1/551131/1">Russell Stilson</a></td>
<td class="user-id"><span class="user-id"><a href="https://profiles.sports.yahoo.com/profile/xyz">Aaron Commissioner</a></span></td>
<td>other@example.com</td></tr>
</tbody></table>"""

STANDINGS_HTML = """
<table id="standingstable"><tr><th>Rank</th><th>Team</th><th>W-L-T</th><th>PF</th><th>PA</th><th>Streak</th><th>Moves</th></tr>
<tr><td>*1</td><td><a href="/2023/f1/551131/6">Lumi</a></td><td>7-7-0</td><td>1,500.20</td><td>1481.80</td><td>W-1</td><td>64</td></tr>
<tr><td>12</td><td><a href="/2023/f1/551131/3">Infirmary</a></td><td>6-8-0</td><td>1451.94</td><td>1426.48</td><td>W-1</td><td>13</td></tr>
</table>"""


def test_parse_managers_keeps_no_email():
    m = H.parse_managers(BeautifulSoup(TEAMS_HTML, "lxml"), "551131")
    assert m["2"]["team"] == "Camp Gator"
    assert m["2"]["manager"] == "Nico D."
    assert m["1"]["manager"] == "Aaron"
    assert m["2"]["manager_id"] == H.manager_id_for("abc123", "Nico D.")
    assert "@" not in repr(m)


def test_hidden_managers_stay_distinct():
    html = """<table><tbody>
    <tr><td><a href="/2017/f1/5/1">Team One</a></td><td class="user-id">--hidden--</td></tr>
    <tr><td><a href="/2017/f1/5/2">Team Two</a></td><td class="user-id">--hidden--</td></tr>
    </tbody></table>"""
    m = H.parse_managers(BeautifulSoup(html, "lxml"), "5")
    assert m["1"]["manager"] == "Team One" and m["2"]["manager"] == "Team Two"
    assert m["1"]["manager_id"] != m["2"]["manager_id"]


def test_parse_final_standings():
    rows = H.parse_final_standings(BeautifulSoup(STANDINGS_HTML, "lxml"), "551131")
    assert rows[0] == {"team_key": "6", "final_rank": 1, "made_playoffs": True, "wins": 7, "losses": 7,
                       "ties": 0, "pf": 1500.2, "pa": 1481.8, "moves": 64}
    assert (rows[1]["final_rank"], rows[1]["made_playoffs"]) == (12, False)


def test_parse_season_leagues():
    html = '<a href="https://football.fantasysports.yahoo.com/2022/f1/517394">League of Lions</a>' \
           '<a href="/2022/f1/652333">Man Camp</a><a href="/2022/f1/652333/3">Team</a>'
    assert H.parse_season_leagues(BeautifulSoup(html, "lxml"), 2022) == [
        ("League of Lions", "517394"), ("Man Camp", "652333")]


@pytest.mark.parametrize("raw,clean", [("owen", "Owen"), ("Philip D.", "Philip D."),
                                       ("Sam Co-Commissioner", "Sam"), ("--hidden--", "Unknown")])
def test_clean_manager_name(raw, clean):
    assert H.clean_manager_name(raw) == clean


def test_drop_repeated_weeks():
    games = g(15, "1", "2", 100, 90, "playoff") + g(16, "1", "2", 110, 80, "playoff") \
        + g(17, "1", "2", 110, 80, "playoff")
    kept = H.drop_repeated_weeks(games)
    assert sorted({x["week"] for x in kept}) == [15, 16]
    assert len(kept) == 4


def test_aliases_merge_and_refuse_same_season_clash(hist):
    # "x" only played 2024 (as team 2) -> merge into "d" who has no 2024 team? d has one: clash.
    hist["seasons"]["2024"]["teams"][1]["manager_id"] = "x"     # b's 2024 slot becomes x
    merged, refused = M.apply_aliases(hist, {"x": "b", "a": "c"})
    assert refused == ["a"]                                    # a and c both played 2024
    mids_2024 = [t["manager_id"] for t in merged["seasons"]["2024"]["teams"]]
    assert mids_2024.count("b") == 1 and "x" not in mids_2024
    assert hist["seasons"]["2024"]["teams"][1]["manager_id"] == "x"   # input untouched
    games = M.games_frame(merged)
    assert set(games["mid"]) == {"a", "b", "c", "d"}


def test_close_sad_robbed_exact(frames):
    games, teams = frames
    t = M.manager_table(games, teams).set_index("mid")
    assert (t.loc["c", "sad_wins"], t.loc["d", "sad_wins"], t.loc["a", "sad_wins"]) == (1, 1, 0)
    assert (t.loc["a", "robbed"], t.loc["b", "robbed"], t.loc["c", "robbed"]) == (2, 1, 0)
    assert (t.loc["c", "close_w"], t.loc["c", "close_l"]) == (1, 0)   # 88.5-88 in 2025
    assert (t.loc["a", "close_w"], t.loc["a", "close_l"]) == (0, 1)   # margins of exactly 10 don't count
    assert t.loc["a", "pa_pg"] == pytest.approx((90 + 120 + 120 + 88.5) / 4)


def test_season_luck_exact(frames):
    games, _ = frames
    sl = M.season_luck(games).set_index(["season", "mid"])
    assert sl.loc[(2024, "a"), "luck"] == pytest.approx(1 - (1 + 2 / 3))
    assert sl.loc[(2024, "c"), "luck"] == pytest.approx(2 - (1 / 3 + 1))
    assert sl.loc[(2025, "d"), "expected"] == pytest.approx(1 / 3)
    top = M.season_luck(games).iloc[0]
    # C 2024 (2 - 4/3) and D 2025 (1 - 1/3) tie at +0.667: earlier season first
    assert (top["season"], top["mid"]) == (2024, "c")


def test_week1_tuesday_follows_labor_day():
    import datetime
    assert H.week1_tuesday(2017) == datetime.date(2017, 9, 5)
    assert H.week1_tuesday(2021) == datetime.date(2021, 9, 7)
    assert H.week1_tuesday(2026) == datetime.date(2026, 9, 8)


def test_reseason_transactions_moves_year_and_week():
    import datetime
    # Parsed as if live season: Oct 20 2026 and Jan 2 2027.
    rows = [{"transaction_key": "2026-10-20-3", "timestamp": int(datetime.datetime(2026, 10, 20, 14, 6).timestamp()), "week": 7},
            {"transaction_key": "2027-01-02-5", "timestamp": int(datetime.datetime(2027, 1, 2, 9, 0).timestamp()), "week": 17}]
    out = H.reseason_transactions(rows, 2020, 16)
    assert datetime.datetime.fromtimestamp(out[0]["timestamp"]).date() == datetime.date(2020, 10, 20)
    assert out[0]["week"] == 7                         # Sep 8 2020 + 6 weeks = Oct 20
    assert out[0]["transaction_key"] == "2020-10-20-3"
    assert datetime.datetime.fromtimestamp(out[1]["timestamp"]).year == 2021
    assert out[1]["week"] == 16                        # clamped to the season's last week


def test_past_lineups_get_eligibility_from_slots():
    from src.webdash import _past_season_frames
    players = {"roster_cols": ["week", "team_key", "player_key", "player_name", "slot", "points"],
               "rosters": [[1, "1", "p1", "Runner", "RB", 10.0], [2, "1", "p1", "Runner", "BN", 4.0],
                           [1, "1", "p2", "Flexer", "W/R/T", 8.0], [1, "1", "p3", "Known", "BN", 2.0],
                           [1, "1", "p4", "Mystery", "BN", 1.0]]}
    hist_elig = {"p1": {"RB"}}
    r = _past_season_frames(players, {"p3": "TE"}, hist_elig).set_index(["week", "player_key"])
    assert r.loc[(2, "p1"), "eligible_positions"] == "RB"      # benched, but started at RB elsewhere
    assert r.loc[(1, "p2"), "eligible_positions"] == "WR"      # unknown flex starter -> fills the flex
    assert r.loc[(1, "p3"), "eligible_positions"] == "TE"      # from the live season
    assert r.loc[(1, "p4"), "eligible_positions"] == ""        # unknown and benched: can't be placed


def test_commissioner_moves_become_a_trade():
    from src.webdash import commissioner_trades
    rosters = pd.DataFrame([
        {"week": 3, "team_key": "6", "player_key": "bell"}, {"week": 3, "team_key": "3", "player_key": "julio"},
        {"week": 3, "team_key": "2", "player_key": "dak"},
    ])
    tx = pd.DataFrame([
        # team 6 "re-adds" Bell it already held: no-op
        {"transaction_key": "k1", "player_key": "bell", "type": "add/drop", "week": 4, "timestamp": 100, "team_key": "6", "player_name": "Bell", "move_type": "add", "faab_spent": None},
        # the swap, split across two days
        {"transaction_key": "k2", "player_key": "julio", "type": "add/drop", "week": 4, "timestamp": 50, "team_key": "6", "player_name": "Julio", "move_type": "add", "faab_spent": None},
        {"transaction_key": "k3", "player_key": "bell", "type": "add/drop", "week": 4, "timestamp": 120, "team_key": "3", "player_name": "Bell", "move_type": "add", "faab_spent": None},
        # a real waiver pickup: team 2 dropped Dak first
        {"transaction_key": "k4", "player_key": "dak", "type": "add/drop", "week": 4, "timestamp": 90, "team_key": "2", "player_name": "Dak", "move_type": "drop", "faab_spent": None},
        {"transaction_key": "k5", "player_key": "dak", "type": "add/drop", "week": 4, "timestamp": 95, "team_key": "3", "player_name": "Dak", "move_type": "add", "faab_spent": None},
    ])
    out = commissioner_trades(tx, rosters)
    trade = out[out.move_type == "trade-in"]
    assert sorted(zip(trade.team_key, trade.player_key)) == [("3", "bell"), ("6", "julio")]
    assert trade.timestamp.nunique() == 1 and trade.transaction_key.nunique() == 1
    assert list(out[out.move_type == "add"].player_key) == ["dak"]


def test_season_table_exact(frames):
    games, teams = frames
    st = M.season_table(games, teams).set_index(["season", "mid"])
    a = st.loc[(2024, "a")]
    assert (a["wins"], a["losses"]) == (1, 1)
    assert a["pa_pg"] == pytest.approx(105.0)                  # 90, 120
    assert a["pa_rank"] == 1 and a["ap_rank"] == 1
    assert a["expected"] == pytest.approx(1 + 2 / 3)
    assert a["luck"] == pytest.approx(1 - (1 + 2 / 3))
    assert (a["median_w"], a["robbed"]) == (2, 1)              # above median both weeks, lost wk2
    assert (a["final_rank"], bool(a["made_playoffs"])) == (1, True)
    assert st.loc[(2024, "b"), "robbed"] == 1                  # 90 > 85 median, lost
    assert st.loc[(2025, "d"), "pa_pg"] == pytest.approx((75 + 130) / 2)


def test_rivalries_exact(frames):
    riv = {(r["a"], r["b"]): r for r in M.rivalries(frames[0])}
    ab = riv[("b", "a")]
    assert (ab["games"], ab["a_w"], ab["b_w"], ab["t"]) == (3, 2, 1, 0)
    assert (ab["playoff_games"], ab["a_playoff_w"], ab["b_playoff_w"]) == (1, 1, 0)
    assert ab["a_pts"] == pytest.approx(90 + 120 + 100) and ab["b_pts"] == pytest.approx(100 + 100 + 90)
    assert ab["last"] == {"season": 2025, "week": 3, "winner": "b"}
    ca = riv[("c", "a")]
    assert (ca["a_w"], ca["b_w"], ca["a_playoff_w"], ca["b_playoff_w"]) == (2, 1, 0, 1)
    bd = riv[("b", "d")]
    assert (bd["games"], bd["a_w"], bd["b_w"], bd["t"]) == (2, 1, 0, 1)   # consolation 2024 wk3 excluded
    cd = riv[("c", "d")]
    assert (cd["a_w"], cd["b_w"]) == (1, 1)
    order = [(r["a"], r["b"]) for r in M.rivalries(frames[0])]
    assert order[:2] == [("b", "a"), ("c", "a")] and order[2:] == [("c", "d"), ("b", "d")]   # 3 games first; then 1-1 before 1-0-1


def test_schedule_records(frames):
    games, teams = frames
    recs = {r["label"]: r for r in M.record_book(games, teams)}
    assert (recs["Most points against"]["value"], recs["Most points against"]["mid"], recs["Most points against"]["season"]) == (105.0, "a", 2024)
    assert (recs["Most robbed losses"]["value"], recs["Most robbed losses"]["mid"], recs["Most robbed losses"]["season"]) == (1, "a", 2024)


def test_stale_transaction_parser_marks_season_incomplete():
    """Season files read before DEF claims were parsed (no txn_parser marker)
    or before losing FAAB bids were read must be re-read, but complete lineups
    alone don't force a full re-pull."""
    season = {"games": [{"week": 1}, {"week": 2}], "teams": [{"team_key": "1"}, {"team_key": "2"}]}
    rosters = [[w, t, "p", "P", "QB", 1.0] for w in (1, 2) for t in ("1", "2")]
    old = {"rosters": rosters, "transactions": [{"x": 1}]}
    assert H.rosters_complete(old, season)
    assert not H.players_complete(old, season)
    fresh = dict(old, txn_parser=H.TXN_PARSER_VERSION)
    assert not H.players_complete(fresh, season)          # FAAB bids not read yet
    assert H.players_complete(dict(fresh, faab_offers=[]), season)
    assert not H.rosters_complete({"rosters": rosters[:-1]}, season)
