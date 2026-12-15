"""Playoff bracket: seeds, round-by-round matchups and odds.

Fixed 6-team bracket, no reseeding (config.yaml `playoffs`):
  week 15  round one:  3 v 6, 4 v 5   (seeds 1 and 2 have byes)
  week 16  semifinals: 1 v winner(4 v 5), 2 v winner(3 v 6)
  week 17  final

Seeds come from the regular season: wins (ties count 0.5), tiebreak points
for. Until the regular season is complete the seeds are the current
standings and the bracket is marked "projected".

Odds use the same scoring model as src/simulate.py: each team's weekly
score ~ Normal(regular-season PPG, population sigma). A single game's win
chance is exact: P(A > B) = Phi((mu_a - mu_b) / sqrt(sd_a^2 + sd_b^2)).
Round and title odds are simulated, holding any playoff result already
played fixed.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

ROUND_NAMES = ("Round one", "Semifinals", "Final")


def seed_order(regular: pd.DataFrame) -> list[str]:
    """Team keys by wins (ties = 0.5) desc, then points for desc."""
    g = regular.groupby("team_key").agg(
        wins=("result", lambda r: float((r == "W").sum()) + 0.5 * float((r == "T").sum())),
        pf=("points_for", "sum"),
    )
    return list(g.sort_values(["wins", "pf"], ascending=False).index)


def win_prob(mu_a: float, sd_a: float, mu_b: float, sd_b: float) -> float:
    """P(A outscores B) when both scores are independent normals."""
    spread = math.sqrt(sd_a ** 2 + sd_b ** 2)
    if spread == 0:
        return 1.0 if mu_a > mu_b else (0.0 if mu_a < mu_b else 0.5)
    z = (mu_a - mu_b) / spread
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _team_stats(regular: pd.DataFrame) -> pd.DataFrame:
    return regular.groupby("team_key").agg(
        ppg=("points_for", "mean"),
        sigma=("points_for", lambda s: s.std(ddof=0)),
    ).fillna(0.0)


def _result(playoff_games: pd.DataFrame, a: str, b: str, week: int) -> dict | None:
    """Score of a completed playoff game between a and b in that week."""
    if playoff_games is None or playoff_games.empty:
        return None
    row = playoff_games[(playoff_games["week"] == week) & (playoff_games["team_key"] == a)
                        & (playoff_games["opp_key"] == b) & (playoff_games["is_complete"] == 1)]
    if row.empty:
        return None
    pa, pb = float(row["points_for"].iloc[0]), float(row["points_against"].iloc[0])
    return {"a": round(pa, 2), "b": round(pb, 2), "winner": a if pa >= pb else b}


def build_bracket(regular: pd.DataFrame, playoff_games: pd.DataFrame | None, *,
                  weeks: tuple[int, int, int] = (15, 16, 17), num_teams: int = 6,
                  complete: bool = True, num_sims: int = 20000,
                  random_seed: int | None = 0) -> dict:
    """Bracket payload for the Film Room's Playoffs tab.

    regular: completed regular-season matchup rows (team_key, opp_key,
    points_for, result). playoff_games: playoff-week rows (may be empty).
    complete: whether the regular season is finished (else "projected").
    """
    if num_teams != 6:
        raise ValueError("only the 6-team, 2-bye bracket is implemented")
    seeds = seed_order(regular)[:num_teams]
    stats = _team_stats(regular)
    mu = {k: float(stats.loc[k, "ppg"]) for k in seeds}
    sd = {k: float(stats.loc[k, "sigma"]) for k in seeds}
    s = {i + 1: k for i, k in enumerate(seeds)}
    w1, w2, w3 = weeks

    def game(a: str | None, b: str | None, week: int, slot: str) -> dict:
        g = {"slot": slot, "week": week, "a": a, "b": b, "pA": None, "score": None, "winner": None}
        if a and b:
            g["pA"] = round(win_prob(mu[a], sd[a], mu[b], sd[b]), 3)
            res = _result(playoff_games, a, b, week)
            if res:
                g["score"] = [res["a"], res["b"]]
                g["winner"] = res["winner"]
        return g

    r1 = [game(s[4], s[5], w1, "4v5"), game(s[3], s[6], w1, "3v6")]
    top = r1[0]["winner"]
    bottom = r1[1]["winner"]
    r2 = [game(s[1], top, w2, "1vW45"), game(s[2], bottom, w2, "2vW36")]
    fin = game(r2[0]["winner"], r2[1]["winner"], w3, "final")

    odds = _simulate(seeds, mu, sd, r1, r2, fin, num_sims, random_seed)
    return {
        "status": "set" if complete else "projected",
        "weeks": list(weeks),
        "rounds": [{"name": ROUND_NAMES[0], "week": w1, "games": r1},
                   {"name": ROUND_NAMES[1], "week": w2, "games": r2},
                   {"name": ROUND_NAMES[2], "week": w3, "games": [fin]}],
        "seeds": [{"seed": i + 1, "key": k, "ppg": round(mu[k], 2), "sigma": round(sd[k], 2)}
                  for i, k in enumerate(seeds)],
        "odds": odds,
        "champion": fin["winner"],
    }


def _simulate(seeds, mu, sd, r1, r2, fin, num_sims, random_seed) -> dict:
    """Round-by-round odds per seeded team, respecting results already in."""
    rng = np.random.default_rng(random_seed)
    n = num_sims

    def play(a: np.ndarray, b: np.ndarray, known: str | None) -> np.ndarray:
        if known is not None:
            return np.full(n, known, dtype=object)
        sa = np.zeros(n)
        sb = np.zeros(n)
        for k in seeds:
            draw = rng.normal(mu[k], max(sd[k], 1e-9), n)
            sa = np.where(a == k, draw, sa)
            draw = rng.normal(mu[k], max(sd[k], 1e-9), n)
            sb = np.where(b == k, draw, sb)
        return np.where(sa >= sb, a, b)

    full = lambda k: np.full(n, k, dtype=object)  # noqa: E731
    w45 = play(full(r1[0]["a"]), full(r1[0]["b"]), r1[0]["winner"])
    w36 = play(full(r1[1]["a"]), full(r1[1]["b"]), r1[1]["winner"])
    top = play(full(r2[0]["a"]), w45, r2[0]["winner"])
    bottom = play(full(r2[1]["a"]), w36, r2[1]["winner"])
    champ = play(top, bottom, fin["winner"])
    out = {}
    for i, k in enumerate(seeds):
        semis = 1.0 if i < 2 else float(((w45 == k) | (w36 == k)).mean())
        out[k] = {"semis": round(semis, 3), "final": round(float(((top == k) | (bottom == k)).mean()), 3),
                  "title": round(float((champ == k).mean()), 3)}
    return out
