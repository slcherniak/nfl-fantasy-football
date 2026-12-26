"""League history: pull every past Man Camp season the logged-in account can see.

Yahoo gives each season its own league id (2023 = /2023/f1/551131, ...). The
per-year "My Leagues" page lists the account's leagues for that year, so we
walk the years and pick out the league by name. Seasons the account was not
a member of are blocked by Yahoo ("not in this league") and are skipped.

Past seasons never change, so the result is written once to
data/history.json (committed) and only missing seasons are fetched on later
runs. The current season is not stored here beyond its team -> manager map;
its games come from the live tables.

Privacy: Yahoo's /teams page also shows each manager's email. Only the
display name and a hashed profile id are kept; nothing else from that row.

Usage:
    python -m src.history                 # fetch missing seasons
    python -m src.history --refresh 2024  # re-pull one season
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from src import scrape

logger = logging.getLogger(__name__)

HOST = "https://football.fantasysports.yahoo.com"
HISTORY_PATH = Path("data/history.json")
FIRST_YEAR = 2006
MAX_WEEKS = 18

_ROLE_SUFFIX = re.compile(r"\s*\b(Co-)?Commissioner\b\s*", re.I)


def manager_id_for(profile_slug: str | None, display_name: str) -> str:
    """Stable, non-identifying id: a short hash of the Yahoo profile slug
    (falls back to the display name when the profile is hidden)."""
    basis = (profile_slug or f"name:{display_name.lower()}").strip()
    return hashlib.sha1(basis.encode()).hexdigest()[:10]


def display_name(raw: str) -> str:
    """Yahoo display name without the commissioner tag ('' if hidden)."""
    name = _ROLE_SUFFIX.sub(" ", raw or "").strip()
    return "" if not name or name.startswith("--") else name


def clean_manager_name(raw: str) -> str:
    """'Aaron Commissioner' -> 'Aaron'; 'owen' -> 'Owen';
    'Nico De Ruiter' -> 'Nico D.' (first name + last initial only)."""
    name = _ROLE_SUFFIX.sub(" ", raw or "").strip()
    if not name or name.startswith("--"):
        return "Unknown"
    parts = name.split()
    first = parts[0][:1].upper() + parts[0][1:]
    if len(parts) == 1:
        return first
    return f"{first} {parts[1][:1].upper()}."


# --------------------------------------------------------------------------
# Parsers (pure functions on soup; fixture-tested in tests/test_history.py)
# --------------------------------------------------------------------------

def parse_season_leagues(soup: BeautifulSoup, year: int) -> list[tuple[str, str]]:
    """/<year>/f1/myleagues: (league name, league id) for each league."""
    found = []
    for a in soup.select("a[href]"):
        m = re.search(rf"/{year}/f1/(\d+)$", a["href"])
        name = a.get_text(strip=True)
        if m and name and (name, m.group(1)) not in found:
            found.append((name, m.group(1)))
    return found


def parse_managers(soup: BeautifulSoup, league_id: str) -> dict[str, dict[str, str]]:
    """/teams: team_key -> {team name, manager display name, manager_id}.
    Reads only the team link and the manager profile cell."""
    out: dict[str, dict[str, str]] = {}
    for tr in soup.select("table tbody tr"):
        links = [a for a in tr.select("a[href]") if re.search(rf"/f1/{league_id}/(\d+)$", a["href"])]
        if not links:
            continue
        key = re.search(rf"/f1/{league_id}/(\d+)$", links[0]["href"]).group(1)
        team = next((a.get_text(strip=True) for a in links if a.get_text(strip=True)), f"Team {key}")
        cell = tr.select_one("td.user-id") or (tr.find_all("td")[1] if len(tr.find_all("td")) > 1 else None)
        raw = cell.get_text(" ", strip=True) if cell else ""
        prof = cell.select_one("a[href*='/profile/']") if cell else None
        slug = re.search(r"/profile/([^/?#]+)", prof["href"]).group(1) if prof else None
        name = clean_manager_name(raw)
        if slug is None:
            # Hidden profile: no way to follow this person across seasons, so
            # keep them distinct per league slot and label them by team.
            name = team if name == "Unknown" else name
            out[key] = {"team": team, "manager": name,
                        "manager_id": manager_id_for(None, f"{league_id}:{key}:{name}")}
            continue
        out[key] = {"team": team, "manager": name, "full_name": display_name(raw),
                    "manager_id": manager_id_for(slug, name)}
    return out


def parse_final_standings(soup: BeautifulSoup, league_id: str) -> list[dict[str, Any]]:
    """?lhst=stand -> table#standingstable: final rank (a leading * marks a
    playoff team), regular-season W-L-T, PF, PA and season move count."""
    table = soup.select_one("table#standingstable")
    if table is None:
        raise ValueError("standings table not found")
    header = [c.get_text(" ", strip=True) for c in table.select("tr")[0].find_all(["th", "td"])]
    col = {h: i for i, h in enumerate(header)}
    rows = []
    for tr in table.select("tr")[1:]:
        cells = tr.find_all(["td", "th"])
        link = tr.select_one(f"a[href*='/f1/{league_id}/']")
        if not link or len(cells) < len(header):
            continue
        key = re.search(rf"/f1/{league_id}/(\d+)", link["href"]).group(1)
        rank_txt = cells[col["Rank"]].get_text(strip=True)
        w, l, t = (int(x) for x in cells[col["W-L-T"]].get_text(strip=True).split("-"))
        moves = cells[col["Moves"]].get_text(strip=True) if "Moves" in col else ""
        rows.append({
            "team_key": key,
            "final_rank": int(rank_txt.lstrip("*")),
            "made_playoffs": rank_txt.startswith("*"),
            "wins": w, "losses": l, "ties": t,
            "pf": float(cells[col["PF"]].get_text(strip=True).replace(",", "")),
            "pa": float(cells[col["PA"]].get_text(strip=True).replace(",", "")),
            "moves": int(moves) if moves.isdigit() else None,
        })
    return rows


# --------------------------------------------------------------------------
# Fetch
# --------------------------------------------------------------------------

BLOCK_WAIT_SECONDS = 600     # Yahoo 999 blocks usually lift within ~10-30 min
BLOCK_RETRIES = 8
HISTORY_PAGE_SLEEP = 2.5     # slower than the weekly run: this pulls ~2,000 pages


class RateLimitedError(RuntimeError):
    pass


class SeasonScraper(scrape.YahooScraper):
    """YahooScraper pointed at /<year>/f1/<id> instead of /f1/<id>."""

    def __init__(self, year: int, league_id: str, cookies: str | None = None):
        super().__init__(league_id, cookies, sleep=HISTORY_PAGE_SLEEP)
        self.year = year

    def get(self, path: str) -> BeautifulSoup:
        url = f"{HOST}/{self.year}/f1/{self.league_id}{path}"
        login_retries = 2
        for attempt in range(BLOCK_RETRIES + 1):
            response = self.session.get(url, timeout=30)
            if "login.yahoo.com" in response.url:
                # Yahoo occasionally bounces a still-valid session to the
                # login page once; only give up if it keeps happening.
                if login_retries:
                    login_retries -= 1
                    logger.warning("login redirect on %s; retrying in 60s", path)
                    time.sleep(60)
                    continue
                raise scrape.CookiesExpiredError("Yahoo redirected to the login page — refresh YAHOO_COOKIES.")
            # Yahoo answers 999 "Request denied" when it rate-limits; wait it
            # out instead of parsing the denial page as an empty roster.
            if response.status_code == 999 or "Request denied" in response.text[:200]:
                if attempt == BLOCK_RETRIES:
                    raise RateLimitedError(f"Yahoo is still rate-limiting after {BLOCK_RETRIES} waits")
                logger.warning("Yahoo rate limit (999) on %s; waiting %ds", path, BLOCK_WAIT_SECONDS)
                time.sleep(BLOCK_WAIT_SECONDS)
                continue
            response.raise_for_status()
            break
        time.sleep(self.sleep)
        soup = BeautifulSoup(response.text, "lxml")
        if "not allowed to view this page" in soup.get_text(" ", strip=True):
            raise PermissionError(f"{self.year}: account was not in this league")
        return soup


def discover_seasons(league_name: str, years: range, cookies: str | None = None) -> dict[int, str]:
    """year -> league id for every season the account can see."""
    probe = SeasonScraper(years.start, "0", cookies)
    seasons: dict[int, str] = {}
    for year in years:
        r = probe.session.get(f"{HOST}/{year}/f1/myleagues", timeout=30)
        time.sleep(probe.sleep)
        if "login.yahoo.com" in r.url:
            raise scrape.CookiesExpiredError("Yahoo redirected to the login page — refresh YAHOO_COOKIES.")
        for name, lid in parse_season_leagues(BeautifulSoup(r.text, "lxml"), year):
            if name.strip().lower() == league_name.strip().lower():
                seasons[year] = lid
                break
    return seasons


def fetch_season(year: int, league_id: str, cookies: str | None = None) -> dict[str, Any]:
    s = SeasonScraper(year, league_id, cookies)
    managers = parse_managers(s.get("/teams"), league_id)
    standings = parse_final_standings(s.get("?lhst=stand"), league_id)
    reg_weeks = max(r["wins"] + r["losses"] + r["ties"] for r in standings)
    playoff_teams = {r["team_key"] for r in standings if r["made_playoffs"]}

    games = []
    for week in range(1, MAX_WEEKS + 1):
        rows = scrape.parse_matchups(
            s.get(f"?matchup_week={week}&module=matchups"), league_id, week,
            is_complete=True, is_playoffs=week > reg_weeks,
        )
        if not rows or all(r["points_for"] is None for r in rows):
            break
        # Past the last week, Yahoo quietly serves the final week again.
        sig = sorted((r["team_key"], r["opp_key"], r["points_for"]) for r in rows)
        if games and sig == sorted((g["team_key"], g["opp_key"], g["pf"]) for g in games if g["week"] == week - 1):
            break
        for r in rows:
            if week <= reg_weeks:
                kind = "regular"
            elif r["team_key"] in playoff_teams and r["opp_key"] in playoff_teams:
                kind = "playoff"
            else:
                kind = "consolation"
            games.append({"week": week, "team_key": r["team_key"], "opp_key": r["opp_key"],
                          "pf": r["points_for"], "pa": r["points_against"],
                          "result": r["result"], "type": kind})

    name_to_key = {m["team"]: k for k, m in managers.items()}
    try:
        draft = [
            {k: p[k] for k in ("overall", "round", "team_key", "player_name", "position")}
            for p in scrape.parse_draft(s.get("/draftresults"), name_to_key)
        ]
    except Exception as exc:  # draft pages are nice-to-have
        logger.warning("%s draft not parsed: %s", year, exc)
        draft = []

    teams = []
    for r in standings:
        m = managers.get(r["team_key"], {})
        teams.append({**r, "team": m.get("team", f"Team {r['team_key']}"),
                      "manager": m.get("manager", "Unknown"), "manager_id": m.get("manager_id")})
    logger.info("%s: %d teams, %d game rows, %d picks", year, len(teams), len(games), len(draft))
    return {"league_id": league_id, "reg_weeks": reg_weeks, "teams": teams,
            "games": games, "draft": draft}


def drop_repeated_weeks(games: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop any week whose games repeat the previous week exactly (Yahoo
    serves the final week again for week numbers past the season)."""
    by_week: dict[int, list[dict[str, Any]]] = {}
    for g in games:
        by_week.setdefault(g["week"], []).append(g)
    keep, prev = [], None
    for week in sorted(by_week):
        sig = sorted((g["team_key"], g["opp_key"], g["pf"]) for g in by_week[week])
        if sig != prev:
            keep.extend(by_week[week])
        prev = sig
    return keep


PLAYERS_DIR = Path("data/history")


def week1_tuesday(season: int) -> datetime.date:
    """Tuesday after Labor Day (first Monday of September): NFL week 1."""
    d = datetime.date(season, 9, 1)
    labor_day = d + datetime.timedelta(days=(0 - d.weekday()) % 7)
    return labor_day + datetime.timedelta(days=1)


def reseason_transactions(rows: list[dict[str, Any]], season: int, last_week: int) -> list[dict[str, Any]]:
    """The transactions page omits the year, so the parser assumes the live
    season. Move each row to the right season and recompute its week."""
    out = []
    t1 = week1_tuesday(season)
    for r in rows:
        ts = datetime.datetime.fromtimestamp(r["timestamp"])
        ts = ts.replace(year=season if ts.month >= 8 else season + 1)
        week = max(1, min(last_week, (ts.date() - t1).days // 7 + 1))
        key_tail = r["transaction_key"].split("-", 3)[-1]
        out.append({**r, "timestamp": int(ts.timestamp()), "week": week,
                    "transaction_key": f"{ts.date().isoformat()}-{key_tail}"})
    return out


def fetch_season_players(year: int, data: dict[str, Any], cookies: str | None = None) -> dict[str, Any]:
    """Every team's lineup for every week (slot + points) and the full
    transaction log for one past season."""
    lid = data["league_id"]
    s = SeasonScraper(year, lid, cookies)
    weeks = sorted({g["week"] for g in data["games"]})
    rosters = []
    for week in weeks:
        for t in data["teams"]:
            rows = scrape.parse_roster(s.get(f"/{t['team_key']}?week={week}"), t["team_key"], week)
            if not rows:
                raise RuntimeError(f"{year} week {week} team {t['team_key']}: empty lineup page — not saving")
            for r in rows:
                rosters.append([week, t["team_key"], r["player_key"], r["player_name"], r["slot"], r["points"]])
        logger.info("%s week %d: %d roster rows so far", year, week, len(rosters))
    txns = fetch_season_transactions(year, data, cookies, s)
    offers = fetch_season_faab_offers(year, data, cookies, s)
    logger.info("%s: %d roster rows, %d transaction rows, %d FAAB bids", year, len(rosters), len(txns), len(offers))
    return {"season": year, "roster_cols": ["week", "team_key", "player_key", "player_name", "slot", "points"],
            "rosters": rosters, "transactions": txns, "txn_parser": TXN_PARSER_VERSION, "faab_offers": offers}


# Bump when scrape.parse_transactions starts reading rows it used to miss, so
# stored seasons re-read their transaction log. 2 = defense (DEF) claims kept.
TXN_PARSER_VERSION = 2


def fetch_season_transactions(year: int, data: dict[str, Any], cookies: str | None = None,
                              scraper: "SeasonScraper | None" = None) -> list[dict[str, Any]]:
    """The full transaction log for one past season (newest page first)."""
    lid = data["league_id"]
    s = scraper or SeasonScraper(year, lid, cookies)
    txns, seen = [], set()
    for page in range(60):
        path = f"/transactions?transactionsfilter=all&count={page * 25}" if page else "/transactions"
        rows = scrape.parse_transactions(s.get(path), lid)
        fresh = [r for r in rows if (r["transaction_key"], r["player_key"], r["move_type"], r["timestamp"]) not in seen]
        if not fresh:
            break
        for r in fresh:
            seen.add((r["transaction_key"], r["player_key"], r["move_type"], r["timestamp"]))
        txns.extend(fresh)
    return reseason_transactions(txns, year, max(g["week"] for g in data["games"]))


def fetch_season_faab_offers(year: int, data: dict[str, Any], cookies: str | None = None,
                             scraper: "SeasonScraper | None" = None) -> list[dict[str, Any]]:
    """Every contested waiver claim of one past season with the winning and
    losing bids (the FAB Offers tab; the main log shows winners only)."""
    lid = data["league_id"]
    s = scraper or SeasonScraper(year, lid, cookies)
    offers, seen = [], set()
    for page in range(40):
        path = f"/transactions?transactionsfilter=faab&count={page * 25}" if page else "/transactions?transactionsfilter=faab"
        rows = scrape.parse_faab_offers(s.get(path), lid)
        fresh = [r for r in rows if (r["transaction_key"], r["team_key"], r["result"]) not in seen]
        if not fresh:
            break
        for r in fresh:
            seen.add((r["transaction_key"], r["team_key"], r["result"]))
        offers.extend(fresh)
    return reseason_transactions(offers, year, max(g["week"] for g in data["games"]))


def rosters_complete(players: dict[str, Any], season_data: dict[str, Any]) -> bool:
    """Every team has a lineup every week."""
    have = {(r[0], str(r[1])) for r in players.get("rosters", [])}
    weeks = {g["week"] for g in season_data["games"]}
    need = {(w, str(t["team_key"])) for w in weeks for t in season_data["teams"]}
    return need <= have


def players_complete(players: dict[str, Any], season_data: dict[str, Any]) -> bool:
    """Every team has a lineup every week, and transactions were read by the
    current parser (older files lack every DEF claim)."""
    return (rosters_complete(players, season_data) and bool(players.get("transactions"))
            and players.get("txn_parser", 1) >= TXN_PARSER_VERSION and "faab_offers" in players)


def load_players(season: int, folder: Path = PLAYERS_DIR) -> dict[str, Any] | None:
    """A season's lineup data, or None if missing or incomplete."""
    f = folder / f"players_{season}.json"
    if not f.exists():
        return None
    players = json.loads(f.read_text())
    hist = load_history()
    data = hist.get("seasons", {}).get(str(season))
    return players if data is None or players_complete(players, data) else None


def load_history(path: Path = HISTORY_PATH) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text())
    return {"seasons": {}, "current": None}


def main(argv: list[str] | None = None) -> None:
    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description="Pull past Man Camp seasons into data/history.json")
    parser.add_argument("--league-name", default="Man Camp")
    parser.add_argument("--refresh", type=int, nargs="*", default=[], help="re-pull these seasons")
    parser.add_argument("--out", default=str(HISTORY_PATH))
    parser.add_argument("--cookies-file", help="read Yahoo cookies from this file (e.g. an older login that "
                        "played seasons the main account can't see) instead of YAHOO_COOKIES")
    parser.add_argument("--years", type=int, nargs="*", help="only these seasons")
    parser.add_argument("--players", action="store_true",
                        help="also pull weekly lineups + transactions for stored seasons missing them")
    parser.add_argument("--managers-only", action="store_true",
                        help="re-read each stored season's /teams page (names, ids) without re-pulling games")
    args = parser.parse_args(argv)
    load_dotenv(Path(".env"))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    out = Path(args.out)
    hist = load_history(out)
    cookies = Path(args.cookies_file).read_text().strip() if args.cookies_file else None
    only = set(args.years or [])
    this_year = datetime.date.today().year if datetime.date.today().month >= 8 else datetime.date.today().year - 1
    years = range(min(only), max(only) + 1) if only else range(FIRST_YEAR, this_year + 1)
    found = {} if args.managers_only else discover_seasons(args.league_name, years, cookies)
    found = {y: lid for y, lid in found.items() if not only or y in only}
    logger.info("Seasons visible to this account: %s", found or "(skipped)")

    if args.managers_only:
        for year, data in hist["seasons"].items():
            if only and int(year) not in only:
                continue
            try:
                m = parse_managers(SeasonScraper(int(year), data["league_id"], cookies).get("/teams"), data["league_id"])
            except PermissionError as exc:   # another login's season (e.g. 2015-16)
                logger.info("skipping %s managers: %s", year, exc)
                continue
            for t in data["teams"]:
                if t["team_key"] in m:
                    t.update(manager=m[t["team_key"]]["manager"], manager_id=m[t["team_key"]]["manager_id"],
                             full_name=m[t["team_key"]].get("full_name", ""))
            data["games"] = drop_repeated_weeks(data["games"])
        found = {}
    for year, lid in sorted(found.items()):
        if year == this_year:
            continue  # the live season comes from the main tables
        if str(year) in hist["seasons"] and year not in args.refresh:
            continue
        try:
            hist["seasons"][str(year)] = fetch_season(year, lid, cookies)
        except PermissionError as exc:
            logger.warning("%s", exc)
        out.write_text(json.dumps(hist, indent=1, ensure_ascii=False))

    # Current season: team -> manager map so live games join the history.
    # The live league isn't on the per-year page; it's the configured one.
    live_id = found.get(this_year) or os.environ.get("LEAGUE_ID")
    if live_id and not only:
        cur = scrape.YahooScraper(live_id)
        hist["current"] = {"season": this_year, "league_id": live_id,
                           "teams": parse_managers(cur.get("/teams"), live_id)}
    out.write_text(json.dumps(hist, indent=1, ensure_ascii=False))
    logger.info("Wrote %s (%d past seasons)", out, len(hist["seasons"]))

    if args.players:
        PLAYERS_DIR.mkdir(parents=True, exist_ok=True)
        for year, data in sorted(hist["seasons"].items()):
            if only and int(year) not in only:
                continue
            f = PLAYERS_DIR / f"players_{year}.json"
            stored = json.loads(f.read_text()) if f.exists() else None
            if stored and int(year) not in args.refresh and players_complete(stored, data):
                continue
            if stored and int(year) not in args.refresh and rosters_complete(stored, data):
                # Lineups are fine; re-read only what is stale (~40 pages for
                # the log, a few for FAAB bids) instead of every lineup page.
                try:
                    if stored.get("txn_parser", 1) < TXN_PARSER_VERSION or not stored.get("transactions"):
                        stored["transactions"] = fetch_season_transactions(int(year), data, cookies)
                        stored["txn_parser"] = TXN_PARSER_VERSION
                    if "faab_offers" not in stored:
                        stored["faab_offers"] = fetch_season_faab_offers(int(year), data, cookies)
                except PermissionError as exc:   # another login's season (e.g. 2015-16)
                    logger.warning("skipping %s transactions: %s", year, exc)
                    continue
                f.write_text(json.dumps(stored, separators=(",", ":"), ensure_ascii=False))
                logger.info("Re-read transactions/FAAB bids -> %s", f)
                continue
            f.write_text(json.dumps(fetch_season_players(int(year), data, cookies), separators=(",", ":"), ensure_ascii=False))
            logger.info("Wrote %s", f)


if __name__ == "__main__":
    main()
