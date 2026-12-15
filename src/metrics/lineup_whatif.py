"""Lineup what-ifs: which start/sit calls changed the playoff field.

Counterfactual rules (one game changes at a time, everything else as played):
- A lineup change adds its points to the team's official score; the
  opponent's score is unchanged. Official scores, not roster sums, are the
  base because Yahoo stat corrections can leave the two a point or so apart.
- A "swap" moves one bench player into a starter's slot he is eligible for
  (FLEX = W/R/T). IR stashes are not start/sit calls.
- A loss is "fixable" when the smallest single swap beating the margin
  exists; failing that, the smallest pair of swaps using four different
  players. Bigger rebuilds are left to the perfect-lineup table.
- Seeding is the league's: wins (ties 0.5), then total points for.
"""

from __future__ import annotations

from itertools import combinations

import pandas as pd

from src.bracket import seed_order
from src.metrics.efficiency import weekly_efficiency
from src.metrics.fun import _eligible_for, _pts


def reconcile(rosters: pd.DataFrame, matchups: pd.DataFrame, non_starting) -> pd.DataFrame:
    """Yahoo sometimes leaves one starter's points blank on the team page
    though the game counted them. When exactly one starter is blank and the
    official score is higher than the rest of the lineup, the difference is
    his. Otherwise he'd read as 0 and every bench player would look better."""
    r = rosters.copy()
    official = matchups.set_index(["week", "team_key"])["points_for"]
    for (w, k), g in r.groupby(["week", "team_key"]):
        if (w, k) not in official.index:
            continue
        st = g[~g["slot"].isin(non_starting)]
        blank = st[st["points"].isna()]
        gap = float(official.loc[(w, k)]) - float(st["points"].sum())
        if len(blank) == 1 and gap > 0.005:
            r.loc[blank.index, "points"] = round(gap, 2)
    return r


def legal_swaps(group: pd.DataFrame, flex: dict[str, list[str]],
                non_starting) -> list[dict]:
    """Every positive bench-for-starter swap in one team-week, best first."""
    starters = group[~group["slot"].isin(non_starting)]
    bench = group[group["slot"] == "BN"]
    out = []
    for b in bench.itertuples():
        b_pts = _pts(b.points)
        b_elig = set(p for p in str(b.eligible_positions or "").split(",") if p)
        for s in starters.itertuples():
            s_pts = _pts(s.points)
            if b_pts > s_pts and _eligible_for(s.slot, b_elig, flex):
                out.append({"benched": b.player_name, "benchedPts": round(b_pts, 2),
                            "started": s.player_name, "startedPts": round(s_pts, 2),
                            "slot": s.slot, "gain": round(b_pts - s_pts, 2)})
    return sorted(out, key=lambda x: -x["gain"])


def smallest_fix(swaps: list[dict], margin: float) -> list[dict] | None:
    """The least lineup change that outscores `margin`: one swap if any
    single swap does it, else the cheapest pair with four distinct players."""
    singles = [s for s in swaps if s["gain"] > margin]
    if singles:
        return [min(singles, key=lambda s: s["gain"])]
    best = None
    for a, b in combinations(swaps, 2):
        if a["benched"] == b["benched"] or a["started"] == b["started"]:
            continue
        g = a["gain"] + b["gain"]
        if g > margin and (best is None or g < best[0]):
            best = (g, [a, b])
    return best[1] if best else None


def rescore(matchups: pd.DataFrame, delta: dict[tuple[int, str], float]) -> pd.DataFrame:
    """Add points to (week, team) scores and re-decide every affected game."""
    m = matchups.copy()
    add = m.apply(lambda r: delta.get((int(r.week), r.team_key), 0.0), axis=1)
    m["points_for"] = m["points_for"] + add
    opp = m.set_index(["week", "team_key"])["points_for"]
    m["points_against"] = [float(opp.loc[(w, o)]) for w, o in zip(m["week"], m["opp_key"])]
    m["result"] = ["W" if pf > pa else "L" if pf < pa else "T"
                   for pf, pa in zip(m["points_for"], m["points_against"])]
    return m


def _record(m: pd.DataFrame, key: str) -> dict:
    r = m.loc[m["team_key"] == key, "result"]
    return {"w": int((r == "W").sum()), "l": int((r == "L").sum()), "t": int((r == "T").sum())}


def lineup_whatifs(matchups: pd.DataFrame, rosters: pd.DataFrame, slots: dict[str, int],
                   flex: dict[str, list[str]], non_starting, num_playoff: int = 6,
                   num_byes: int = 2) -> dict:
    """Fixable losses and what each would have done to the seeds, the
    points-for tiebreak swings, and perfect-lineup records."""
    m = matchups[(matchups["is_playoffs"] == 0) & (matchups["is_complete"] == 1)].copy()
    if m.empty or rosters.empty:
        return {}
    weeks = set(int(w) for w in m["week"].unique())
    r = reconcile(rosters[rosters["week"].isin(weeks)], m, non_starting)
    groups = {(int(w), k): g for (w, k), g in r.groupby(["week", "team_key"])}
    swaps = {wk: legal_swaps(g, flex, non_starting) for wk, g in groups.items()}

    base = seed_order(m)
    seed = {k: i + 1 for i, k in enumerate(base)}
    field, byes = set(base[:num_playoff]), set(base[:num_byes])

    flips = []
    for row in m[m["result"] == "L"].sort_values(["week", "team_key"]).itertuples():
        margin = float(row.points_against - row.points_for)
        fix = smallest_fix(swaps.get((int(row.week), row.team_key), []), margin)
        if not fix:
            continue
        gain = round(sum(s["gain"] for s in fix), 2)
        order = seed_order(rescore(m, {(int(row.week), row.team_key): gain}))
        new = {k: i + 1 for i, k in enumerate(order)}
        moves = [{"key": k, "from": seed[k], "to": new[k]} for k in base
                 if new[k] != seed[k] and min(seed[k], new[k]) <= num_playoff]
        if set(order[:num_playoff]) != field:
            impact = "field"
        elif set(order[:num_byes]) != byes:
            impact = "bye"
        elif moves:
            impact = "seed"
        else:
            impact = None
        flips.append({"week": int(row.week), "key": row.team_key, "opp": row.opp_key,
                      "pf": round(float(row.points_for), 2), "pa": round(float(row.points_against), 2),
                      "margin": round(margin, 2), "swaps": fix, "gain": gain,
                      "moves": sorted(moves, key=lambda x: x["to"]), "impact": impact})

    # Points-for tiebreak: teams level on wins with the last seed but outside
    # the field, and the single swaps (any week, win or loss) that close the gap.
    wins = m.groupby("team_key")["result"].apply(
        lambda x: float((x == "W").sum()) + 0.5 * float((x == "T").sum()))
    pf = m.groupby("team_key")["points_for"].sum()
    last = base[num_playoff - 1] if len(base) >= num_playoff else None
    tiebreak = []
    for k in base[num_playoff:]:
        if last is None or wins[k] != wins[last]:
            continue
        gap = round(float(pf[last] - pf[k]), 2)
        best = []
        for (w, key), sw in swaps.items():
            if key == k and sw and sw[0]["gain"] > gap:
                best.append({"week": w, **sw[0]})
        tiebreak.append({"key": k, "over": last, "gap": gap,
                         "swaps": sorted(best, key=lambda x: -x["gain"])})

    # Perfect lineups: one team at a time, then everyone at once.
    bench = {}
    for row in weekly_efficiency(r, slots, flex, non_starting).itertuples():
        bench[(int(row.week), row.team_key)] = max(0.0, float(row.optimal_points - row.actual_points))
    perfect = []
    for k in base:
        mine = {wk: v for wk, v in bench.items() if wk[1] == k}
        alt = rescore(m, mine)
        order = seed_order(alt)
        perfect.append({"key": k, "seed": seed[k], "perfectSeed": order.index(k) + 1,
                        "actual": _record(m, k), "perfect": _record(alt, k),
                        "benchPts": round(sum(mine.values()), 1),
                        "fixable": sum(1 for f in flips if f["key"] == k)})
    everyone = seed_order(rescore(m, bench))

    # Who benefited: the winners of those fixable games. "Without" applies
    # every one of a team's gifted wins at once; "atStake" counts the single
    # games that alone would have cost it a playoff spot or a bye.
    beneficiaries = []
    for k in base:
        gifts = [f for f in flips if f["opp"] == k]
        if not gifts:
            continue
        alt = rescore(m, {(f["week"], f["key"]): f["gain"] for f in gifts})
        mv = [next((x for x in f["moves"] if x["key"] == k), None) for f in gifts]
        beneficiaries.append({
            "key": k, "seed": seed[k], "record": _record(m, k),
            "without": _record(alt, k), "seedWithout": seed_order(alt).index(k) + 1,
            "spot": sum(1 for x in mv if x and x["from"] <= num_playoff < x["to"]),
            "bye": sum(1 for x in mv if x and x["from"] <= num_byes < x["to"] <= num_playoff),
            "games": [{"week": f["week"], "opp": f["key"], "margin": f["margin"],
                       "gain": f["gain"], "swaps": f["swaps"]} for f in gifts],
        })
    beneficiaries.sort(key=lambda b: (-len(b["games"]), b["seed"]))

    return {"flips": flips, "tiebreak": tiebreak, "perfect": perfect,
            "beneficiaries": beneficiaries,
            "allPerfect": everyone, "seeds": base,
            "numPlayoff": num_playoff, "numByes": num_byes}
