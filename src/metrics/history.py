"""All-time league history metrics, keyed by manager (team names change
every year; the person doesn't).

Inputs come from src/history.py's data/history.json plus, optionally, the
live season's completed regular-season games. Conventions:

- "regular" games feed records, win %, all-play and luck; "playoff" games
  (both teams in the championship bracket) count for head-to-head and
  playoff records; "consolation" games are ignored everywhere except the
  raw game log.
- Finishes, titles and playoff appearances only count completed seasons.
- All-play: each regular-season week, a team scores a win against every
  team it outscored that week, 0.5 per tie; denominator = teams − 1.
- Luck = actual regular-season wins (ties 0.5) − Σ weekly all-play win %.
"""

from __future__ import annotations

from typing import Any

import pandas as pd

GAME_COLS = ["season", "week", "team_key", "opp_key", "pf", "pa", "result", "type"]


def apply_aliases(hist: dict[str, Any], aliases: dict[str, str] | None) -> tuple[dict[str, Any], list[str]]:
    """Merge manager ids (e.g. a hidden 2017 profile -> the same person's
    real one). A merge that would give one manager two teams in the same
    season is refused. Returns (new hist, list of refused aliases)."""
    import copy

    out = copy.deepcopy(hist)
    refused = []
    for old, new in (aliases or {}).items():
        if not old or not new or old == new:
            continue
        clash = any(
            {t["manager_id"] for t in data["teams"]} >= {old, new}
            for data in out.get("seasons", {}).values()
        )
        if clash:
            refused.append(old)
            continue
        for data in out.get("seasons", {}).values():
            for t in data["teams"]:
                if t["manager_id"] == old:
                    t["manager_id"] = new
        for t in ((out.get("current") or {}).get("teams") or {}).values():
            if t["manager_id"] == old:
                t["manager_id"] = new
    return out, refused


def teams_frame(hist: dict[str, Any]) -> pd.DataFrame:
    rows = []
    for season, data in hist.get("seasons", {}).items():
        n = len(data["teams"])
        for t in data["teams"]:
            rows.append({**t, "season": int(season), "num_teams": n})
    return pd.DataFrame(rows)


def games_frame(
    hist: dict[str, Any],
    live_games: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """One row per team-game across every season, with manager ids joined.

    `live_games` (optional) are the current season's completed regular-season
    rows with columns week, team_key, opp_key, points_for, points_against,
    result; they are tagged with hist["current"]["season"] and its managers.
    """
    frames = []
    key_to_mid: dict[tuple[int, str], str] = {}
    for season, data in hist.get("seasons", {}).items():
        g = pd.DataFrame(data["games"])
        g["season"] = int(season)
        frames.append(g)
        for t in data["teams"]:
            key_to_mid[(int(season), str(t["team_key"]))] = t["manager_id"]
    cur = hist.get("current")
    if cur and live_games is not None and not live_games.empty:
        season = int(cur["season"])
        g = live_games.rename(columns={"points_for": "pf", "points_against": "pa"}).copy()
        g = g[["week", "team_key", "opp_key", "pf", "pa", "result"]]
        g["type"] = "regular"
        g["season"] = season
        frames.append(g)
        for key, t in cur["teams"].items():
            key_to_mid[(season, str(key))] = t["manager_id"]
    if not frames:
        return pd.DataFrame(columns=GAME_COLS + ["mid", "opp_mid"])
    games = pd.concat(frames, ignore_index=True)[GAME_COLS]
    games["team_key"] = games["team_key"].astype(str)
    games["opp_key"] = games["opp_key"].astype(str)
    games["mid"] = [key_to_mid.get((s, k)) for s, k in zip(games["season"], games["team_key"])]
    games["opp_mid"] = [key_to_mid.get((s, k)) for s, k in zip(games["season"], games["opp_key"])]
    return games.sort_values(["season", "week", "team_key"]).reset_index(drop=True)


def manager_names(hist: dict[str, Any]) -> dict[str, str]:
    """manager_id -> display name, preferring the most recent season."""
    names: dict[str, str] = {}
    for season in sorted(hist.get("seasons", {}), key=int):
        for t in hist["seasons"][season]["teams"]:
            names[t["manager_id"]] = t["manager"]
    cur = hist.get("current")
    if cur:
        for t in cur["teams"].values():
            names[t["manager_id"]] = t["manager"]
    return names


def weekly_all_play(games: pd.DataFrame) -> pd.DataFrame:
    """Regular-season all-play per team-week: ap_wins and ap_pct."""
    reg = games[games["type"] == "regular"].copy()
    out = []
    for (_, _), wk in reg.groupby(["season", "week"]):
        n = len(wk)
        for _, r in wk.iterrows():
            others = wk["pf"][wk.index != r.name]
            wins = float((others < r["pf"]).sum()) + 0.5 * float((others == r["pf"]).sum())
            out.append({"season": r["season"], "week": r["week"], "mid": r["mid"],
                        "ap_wins": wins, "ap_pct": wins / (n - 1) if n > 1 else 0.0})
    return pd.DataFrame(out)


def manager_table(games: pd.DataFrame, teams: pd.DataFrame, close_margin: float = 10.0) -> pd.DataFrame:
    """All-time line per manager."""
    reg = games[games["type"] == "regular"].copy()
    reg["w"] = (reg["result"] == "W").astype(float) + 0.5 * (reg["result"] == "T")
    ap = weekly_all_play(games)

    by = reg.groupby("mid")
    out = pd.DataFrame({
        "games": by.size(),
        "wins": by["result"].apply(lambda r: int((r == "W").sum())),
        "losses": by["result"].apply(lambda r: int((r == "L").sum())),
        "ties": by["result"].apply(lambda r: int((r == "T").sum())),
        "actual_wins": by["w"].sum(),
        "pf": by["pf"].sum(),
        "seasons": by["season"].nunique(),
    })
    out["win_pct"] = out["actual_wins"] / out["games"]
    out["ppg"] = out["pf"] / out["games"]
    apg = ap.groupby("mid")
    out["ap_wins"] = apg["ap_wins"].sum()
    out["ap_pct"] = apg["ap_pct"].mean()
    out["luck"] = out["actual_wins"] - apg["ap_pct"].sum()

    # Weekly top score (ties split the week).
    top = reg[reg["pf"] == reg.groupby(["season", "week"])["pf"].transform("max")]
    share = 1.0 / top.groupby(["season", "week"])["mid"].transform("count")
    out["weekly_highs"] = share.groupby(top["mid"]).sum()
    out["weekly_highs"] = out["weekly_highs"].fillna(0.0)

    # Close games (margin < close_margin), sad wins (won below the week's
    # median score) and robbed losses (lost above it); points against.
    med = reg.groupby(["season", "week"])["pf"].transform("median")
    margin = (reg["pf"] - reg["pa"]).abs()
    close = margin < close_margin
    out["close_w"] = ((reg["result"] == "W") & close).groupby(reg["mid"]).sum()
    out["close_l"] = ((reg["result"] == "L") & close).groupby(reg["mid"]).sum()
    out["sad_wins"] = ((reg["result"] == "W") & (reg["pf"] < med)).groupby(reg["mid"]).sum()
    out["robbed"] = ((reg["result"] == "L") & (reg["pf"] > med)).groupby(reg["mid"]).sum()
    out["pa_pg"] = by["pa"].sum() / out["games"]

    if not teams.empty:
        t = teams.groupby("manager_id")
        out["titles"] = t["final_rank"].apply(lambda r: int((r == 1).sum()))
        out["finals"] = t["final_rank"].apply(lambda r: int((r <= 2).sum()))
        out["playoffs"] = t["made_playoffs"].sum().astype(int)
        out["completed"] = t.size()
        out["avg_finish"] = t["final_rank"].mean()
        out["best_finish"] = t["final_rank"].min()
        out["last_place"] = (teams["final_rank"] == teams["num_teams"]).groupby(teams["manager_id"]).sum()
    for c in ("titles", "finals", "playoffs", "completed", "last_place", "close_w", "close_l", "sad_wins", "robbed"):
        out[c] = out[c].fillna(0).astype(int) if c in out else 0
    out = out.reset_index().rename(columns={"index": "mid"})
    return out.sort_values(["titles", "finals", "win_pct"], ascending=False).reset_index(drop=True)


def season_summary(teams: pd.DataFrame, games: pd.DataFrame) -> list[dict[str, Any]]:
    """One row per completed season: podium, best record, points leader, last."""
    rows = []
    for season, t in teams.groupby("season"):
        t = t.sort_values("final_rank")
        by_rank = {int(r.final_rank): r for r in t.itertuples()}
        n = int(t["num_teams"].iloc[0])
        best = t.assign(wp=(t["wins"] + 0.5 * t["ties"]) / (t["wins"] + t["losses"] + t["ties"])) \
                .sort_values(["wp", "pf"], ascending=False).iloc[0]
        pts = t.sort_values("pf", ascending=False).iloc[0]
        final = games[(games["season"] == season) & (games["type"] == "playoff")]
        final = final[final["week"] == final["week"].max()] if not final.empty else final
        champ = by_rank.get(1)
        champ_game = final[final["mid"] == champ.manager_id] if champ is not None and not final.empty else final.iloc[0:0]

        def who(r: Any) -> dict[str, Any] | None:
            if r is None:
                return None
            return {"mid": r.manager_id, "team": r.team, "record": f"{r.wins}-{r.losses}" + (f"-{r.ties}" if r.ties else "")}

        rows.append({
            "season": int(season),
            "champion": who(champ),
            "runner_up": who(by_rank.get(2)),
            "third": who(by_rank.get(3)),
            "best_record": who(next(x for x in t.itertuples() if x.team_key == best["team_key"])),
            "points_leader": {**who(next(x for x in t.itertuples() if x.team_key == pts["team_key"])), "pf": float(pts["pf"])},
            "last": who(by_rank.get(n)),
            "final_score": (float(champ_game["pf"].iloc[0]), float(champ_game["pa"].iloc[0])) if not champ_game.empty else None,
        })
    return rows


def head_to_head(games: pd.DataFrame) -> dict[tuple[str, str], dict[str, int]]:
    """(mid, opp_mid) -> {w, l, t} over regular-season and playoff games."""
    g = games[games["type"].isin(["regular", "playoff"])]
    out: dict[tuple[str, str], dict[str, int]] = {}
    for (a, b), grp in g.groupby(["mid", "opp_mid"]):
        out[(a, b)] = {"w": int((grp["result"] == "W").sum()), "l": int((grp["result"] == "L").sum()),
                       "t": int((grp["result"] == "T").sum())}
    return out


def _longest_streak(results: list[str]) -> int:
    best = cur = 0
    for r in results:
        cur = cur + 1 if r == "W" else 0
        best = max(best, cur)
    return best


def record_book(games: pd.DataFrame, teams: pd.DataFrame) -> list[dict[str, Any]]:
    """All-time records. Each: label, value (number), detail, mid, season, week."""
    reg = games[games["type"] == "regular"]
    real = games[games["type"].isin(["regular", "playoff"])]
    recs: list[dict[str, Any]] = []

    def add(label: str, row: Any, value: float, detail: str) -> None:
        recs.append({"label": label, "value": round(float(value), 2), "detail": detail,
                     "mid": row["mid"], "season": int(row["season"]),
                     "week": int(row["week"]) if "week" in row and pd.notna(row.get("week")) else None})

    if not real.empty:
        r = real.sort_values(["pf", "season", "week"], ascending=[False, True, True]).iloc[0]
        add("Highest score", r, r["pf"], f"vs {{{r['opp_mid']}}}")
        r = reg.sort_values(["pf", "season", "week"], ascending=[True, True, True]).iloc[0]
        add("Lowest score", r, r["pf"], f"vs {{{r['opp_mid']}}}")
        wins = real[real["result"] == "W"].assign(margin=lambda d: d["pf"] - d["pa"])
        r = wins.sort_values(["margin", "season", "week"], ascending=[False, True, True]).iloc[0]
        add("Biggest blowout", r, r["margin"], f"{r['pf']:.2f}–{r['pa']:.2f} over {{{r['opp_mid']}}}")
        r = wins.sort_values(["margin", "season", "week"], ascending=[True, True, True]).iloc[0]
        add("Closest win", r, r["margin"], f"{r['pf']:.2f}–{r['pa']:.2f} over {{{r['opp_mid']}}}")
        losses = real[real["result"] == "L"]
        r = losses.sort_values(["pf", "season", "week"], ascending=[False, True, True]).iloc[0]
        add("Highest score in a loss", r, r["pf"], f"lost to {{{r['opp_mid']}}} ({r['pa']:.2f})")
        r = wins.sort_values(["pf", "season", "week"], ascending=[True, True, True]).iloc[0]
        add("Lowest score in a win", r, r["pf"], f"beat {{{r['opp_mid']}}} ({r['pa']:.2f})")

    if not reg.empty:
        season_rows = reg.groupby(["season", "mid"]).agg(
            games=("pf", "size"), pf=("pf", "sum"),
            wins=("result", lambda s: int((s == "W").sum()))).reset_index()
        season_rows["ppg"] = season_rows["pf"] / season_rows["games"]
        # Only full seasons count for season records.
        full = season_rows[season_rows["games"] == season_rows.groupby("season")["games"].transform("max")]
        if not teams.empty:
            full = full[full["season"].isin(teams["season"].unique())]
        if not full.empty:
            r = full.sort_values(["ppg", "season"], ascending=[False, True]).iloc[0]
            recs.append({"label": "Best season scoring", "value": round(float(r["ppg"]), 2), "detail": "points per game",
                         "mid": r["mid"], "season": int(r["season"]), "week": None})
            r = full.sort_values(["ppg", "season"], ascending=[True, True]).iloc[0]
            recs.append({"label": "Worst season scoring", "value": round(float(r["ppg"]), 2), "detail": "points per game",
                         "mid": r["mid"], "season": int(r["season"]), "week": None})
        streaks = []
        for (season, mid), grp in reg.sort_values("week").groupby(["season", "mid"]):
            streaks.append({"season": season, "mid": mid, "streak": _longest_streak(list(grp["result"]))})
        st = pd.DataFrame(streaks).sort_values(["streak", "season"], ascending=[False, True]).iloc[0]
        recs.append({"label": "Longest win streak", "value": int(st["streak"]), "detail": "regular-season games",
                     "mid": st["mid"], "season": int(st["season"]), "week": None})

    playoffs = games[games["type"] == "playoff"]
    if not playoffs.empty:
        r = playoffs.sort_values(["pf", "season", "week"], ascending=[False, True, True]).iloc[0]
        add("Highest playoff score", r, r["pf"], f"vs {{{r['opp_mid']}}}")

    # Schedule misery, completed seasons only.
    if not reg.empty and not teams.empty:
        st = season_table(games, teams)
        st = st[st["season"].isin(teams["season"].unique())]
        if not st.empty:
            r = st.sort_values(["pa_pg", "season", "mid"], ascending=[False, True, True]).iloc[0]
            recs.append({"label": "Most points against", "value": round(float(r["pa_pg"]), 2),
                         "detail": f"per game, a full season · went {r['wins']}-{r['losses']}",
                         "mid": r["mid"], "season": int(r["season"]), "week": None})
            r = st.sort_values(["robbed", "season", "mid"], ascending=[False, True, True]).iloc[0]
            recs.append({"label": "Most robbed losses", "value": int(r["robbed"]),
                         "detail": "losses while scoring above the week's median",
                         "mid": r["mid"], "season": int(r["season"]), "week": None})
    return recs


def season_luck(games: pd.DataFrame) -> pd.DataFrame:
    """Regular-season luck per manager-season: wins (ties 0.5), expected
    wins (sum of weekly all-play %), luck = wins - expected."""
    reg = games[games["type"] == "regular"].copy()
    reg["w"] = (reg["result"] == "W").astype(float) + 0.5 * (reg["result"] == "T")
    ap = weekly_all_play(games)
    wins = reg.groupby(["season", "mid"])["w"].sum()
    exp = ap.groupby(["season", "mid"])["ap_pct"].sum()
    out = pd.DataFrame({"wins": wins, "expected": exp}).reset_index()
    out["luck"] = (out["wins"] - out["expected"]).round(9)   # exact ties sort by season
    return out.sort_values(["luck", "season"], ascending=[False, True]).reset_index(drop=True)


def season_table(games: pd.DataFrame, teams: pd.DataFrame) -> pd.DataFrame:
    """One row per manager-season (regular season): record, scoring and
    points against per game, all-play % and its rank, expected wins and
    luck, wins against the weekly median, robbed losses and the final finish.
    (Expected wins doubles as "on an average schedule": averaging a team's
    record over every other manager's schedule gives exactly its all-play
    total, since each other team is faced once per week across them.)"""
    reg = games[games["type"] == "regular"].copy()
    med = reg.groupby(["season", "week"])["pf"].transform("median")
    reg["above"] = reg["pf"] > med
    reg["robbed"] = (reg["result"] == "L") & (reg["pf"] > med)
    g = reg.groupby(["season", "mid"])
    out = pd.DataFrame({
        "wins": g["result"].apply(lambda s: int((s == "W").sum())),
        "losses": g["result"].apply(lambda s: int((s == "L").sum())),
        "ties": g["result"].apply(lambda s: int((s == "T").sum())),
        "pf_pg": g["pf"].mean(), "pa_pg": g["pa"].mean(),
        "median_w": g["above"].sum().astype(int), "robbed": g["robbed"].sum().astype(int),
    })
    ap = weekly_all_play(games).groupby(["season", "mid"])["ap_pct"]
    out["ap_pct"] = ap.mean()
    out["expected"] = ap.sum()
    out["luck"] = (out["wins"] + 0.5 * out["ties"] - out["expected"]).round(9)
    out = out.reset_index()
    out["ap_rank"] = out.groupby("season")["ap_pct"].rank(ascending=False, method="min").astype(int)
    out["pa_rank"] = out.groupby("season")["pa_pg"].rank(ascending=False, method="min").astype(int)
    if not teams.empty:
        t = teams.rename(columns={"manager_id": "mid"})[["season", "mid", "team", "final_rank", "made_playoffs", "num_teams"]]
        out = out.merge(t, on=["season", "mid"], how="left")
    return out


def rivalries(games: pd.DataFrame, min_games: int = 1) -> list[dict[str, Any]]:
    """Every pair of managers that has met, regular season + playoffs
    (consolation excluded). `a` is the side with more wins (alphabetical on
    a tie). Most-played first, then the closest."""
    g = games[games["type"].isin(["regular", "playoff"])].dropna(subset=["mid", "opp_mid"])
    g = g[g["mid"] < g["opp_mid"]]           # each game once
    out = []
    for (x, y), grp in g.groupby(["mid", "opp_mid"]):
        if len(grp) < min_games:
            continue
        xw, yw = int((grp["result"] == "W").sum()), int((grp["result"] == "L").sum())
        t = int((grp["result"] == "T").sum())
        po = grp[grp["type"] == "playoff"]
        last = grp.sort_values(["season", "week"]).iloc[-1]
        lw = x if last["result"] == "W" else y if last["result"] == "L" else None
        a, b = (x, y) if (xw, y) >= (yw, x) else (y, x)
        aw, bw = (xw, yw) if a == x else (yw, xw)
        apts = float(grp["pf"].sum() if a == x else grp["pa"].sum())
        bpts = float(grp["pa"].sum() if a == x else grp["pf"].sum())
        apo = int((po["result"] == ("W" if a == x else "L")).sum())
        out.append({"a": a, "b": b, "games": len(grp), "a_w": aw, "b_w": bw, "t": t,
                    "a_pts": round(apts, 2), "b_pts": round(bpts, 2),
                    "playoff_games": len(po), "a_playoff_w": apo, "b_playoff_w": len(po) - apo,
                    "last": {"season": int(last["season"]), "week": int(last["week"]), "winner": lw}})
    return sorted(out, key=lambda r: (-r["games"], abs(r["a_w"] - r["b_w"]), r["a"], r["b"]))
