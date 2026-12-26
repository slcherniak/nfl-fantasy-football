"""Scrape-based fetch layer for Yahoo Fantasy (no API access required).

Yahoo denied programmatic Fantasy API access (it now requires an approved
application), so this module pulls the same data from the league's web pages
using a logged-in session cookie. Everything lands in the same SQLite tables
as the yfpy path (src/fetch.py), so metrics/report/publish are unchanged.

Auth: the full browser Cookie header, from env YAHOO_COOKIES (a GitHub secret
in CI, .env locally). Yahoo sessions eventually expire — when that happens
every request bounces to login.yahoo.com and CookiesExpiredError is raised
with instructions, rather than silently storing garbage.

Page anchors this relies on (verified against the live league, Sept 2026):
  - league home:   "Week N Matchups" header  -> current week
  - #matchupweek li[data-target*="mid1=..&mid2=.."] -> one matchup;
    per side: a.F-link (team name/id), div.Fz-lg (actual), .F-shade (proj)
  - /teams table rows -> team name, manager, FAAB remaining
  - team page ?week=N: table#statTable* rows -> td.pos (slot),
    td.player (name, "Team - POS[,POS]"), td.pts (fantasy points)
"""

from __future__ import annotations

import datetime
import logging
import os
import re
import sqlite3
import time
from typing import Any

import requests
from bs4 import BeautifulSoup

from src import models

logger = logging.getLogger(__name__)

BASE = "https://football.fantasysports.yahoo.com/f1"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)
PAGE_SLEEP_SECONDS = 1.0  # be polite: one page per second


class CookiesExpiredError(RuntimeError):
    pass


class YahooScraper:
    def __init__(self, league_id: str, cookies: str | None = None, sleep: float = PAGE_SLEEP_SECONDS):
        cookies = cookies or os.environ.get("YAHOO_COOKIES")
        if not cookies:
            raise RuntimeError(
                "YAHOO_COOKIES is not set. Copy the Cookie header from a "
                "logged-in browser session (README: 'Yahoo session cookies')."
            )
        self.league_id = str(league_id)
        self.sleep = sleep
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT, "Cookie": cookies.strip()})

    def get(self, path: str) -> BeautifulSoup:
        url = f"{BASE}/{self.league_id}{path}"
        for attempt in range(3):
            response = self.session.get(url, timeout=30)
            if "login.yahoo.com" in response.url:
                raise CookiesExpiredError(
                    "Yahoo redirected to the login page — the session cookies "
                    "have expired. Refresh the YAHOO_COOKIES secret from a "
                    "logged-in browser (README: 'Yahoo session cookies')."
                )
            if response.status_code == 200:
                time.sleep(self.sleep)
                return BeautifulSoup(response.text, "lxml")
            logger.warning("GET %s -> %s (attempt %d)", url, response.status_code, attempt + 1)
            time.sleep(2 ** (attempt + 1))
        response.raise_for_status()
        raise RuntimeError(f"GET {url} failed after retries")


# --------------------------------------------------------------------------
# Parsers (pure functions on soup, unit-testable with fixture HTML)
# --------------------------------------------------------------------------

def parse_current_week(soup: BeautifulSoup) -> int:
    """League home shows the current matchup week as 'Week N Matchups'."""
    m = re.search(r"Week (\d+)\s+Matchups", soup.get_text(" ", strip=True))
    if not m:
        raise ValueError("Could not find 'Week N Matchups' header on league home")
    return int(m.group(1))


def parse_teams(soup: BeautifulSoup, league_id: str) -> list[dict[str, Any]]:
    """/teams page: one row per team with manager and FAAB remaining.

    The first cell holds two anchors to the team page: a logo-only one and a
    text one — the team name is whichever anchor has text.
    """
    rows = []
    for tr in soup.select("table tbody tr"):
        links = [
            a for a in tr.select("a[href]")
            if re.search(rf"/f1/{league_id}/(\d+)$", a["href"])
        ]
        if not links:
            continue
        team_id = int(re.search(rf"/f1/{league_id}/(\d+)$", links[0]["href"]).group(1))
        name = next((a.get_text(strip=True) for a in links if a.get_text(strip=True)), f"Team {team_id}")
        logo = tr.select_one("img[src]")
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        faab = next((c for c in cells if re.fullmatch(r"\$\d+", c)), None)
        manager = cells[1] if len(cells) > 1 else None
        rows.append(
            {
                "team_key": str(team_id),
                "team_id": team_id,
                "name": name,
                "manager": manager,
                "logo_url": logo["src"] if logo else None,
                "faab_remaining": float(faab.lstrip("$")) if faab else None,
            }
        )
    return rows


def _parse_score(side: Any) -> float | None:
    el = side.select_one("div.Fz-lg")
    if el is None:
        return None
    text = el.get_text(strip=True)
    try:
        return float(text)
    except ValueError:
        return None


def parse_matchups(
    soup: BeautifulSoup, league_id: str, week: int, is_complete: bool, is_playoffs: bool
) -> list[dict[str, Any]]:
    """#matchupweek list: two rows per matchup (one per side)."""
    rows: list[dict[str, Any]] = []
    for li in soup.select("#matchupweek li"):
        target = li.get("data-target", "")
        ids = re.search(r"mid1=(\d+)&mid2=(\d+)", target)
        sides = li.select("div.Grid-u-6-13")
        if not ids or len(sides) != 2:
            continue  # placeholder (e.g. TBD playoff pairing) — skip
        id_a, id_b = ids.group(1), ids.group(2)
        score_a, score_b = _parse_score(sides[0]), _parse_score(sides[1])

        for me, opp, pf, pa in ((id_a, id_b, score_a, score_b), (id_b, id_a, score_b, score_a)):
            if is_complete and pf is not None and pa is not None:
                result = "T" if pf == pa else ("W" if pf > pa else "L")
            else:
                result = None
            rows.append(
                {
                    "week": week,
                    "team_key": me,
                    "opp_key": opp,
                    "points_for": pf if is_complete else None,
                    "points_against": pa if is_complete else None,
                    "result": result,
                    "is_playoffs": int(is_playoffs),
                    "is_complete": int(is_complete),
                }
            )
    return rows


# "Ari - RB", "LAR - RB,WR". The captured list is limited to real positions:
# Yahoo's injury tags look the same ("IR-R" = injured reserve, designated to
# return) and once came first in the cell, storing players as position "R".
_POS = r"(?:QB|RB|WR|TE|K|DEF)"
_TEAM_POS_RE = re.compile(rf"\b[A-Za-z]{{2,3}}\s*-\s*({_POS}(?:,{_POS})*)\b")
# Team defenses link to /nfl/teams/<slug>/ and have no numeric id. Yahoo shows
# them as "Browns" one week and "Cleveland" the next, so the key comes from
# the link, not the label.
_TEAM_LINK_RE = re.compile(r"/nfl/teams/([^/?#]+)")


def parse_roster(soup: BeautifulSoup, team_key: str, week: int) -> list[dict[str, Any]]:
    """team page ?week=N: all stat tables (offense, K, DEF)."""
    rows: list[dict[str, Any]] = []
    for table in soup.select("table[id^=statTable]"):
        for tr in table.select("tbody tr"):
            pos_td = tr.select_one("td.pos")
            player_td = tr.select_one("td.player")
            pts_td = tr.select_one("td.pts")
            if pos_td is None or player_td is None:
                continue
            slot = pos_td.get_text(strip=True)
            cell_text = player_td.get_text(" ", strip=True)
            if not cell_text or "(Empty)" in cell_text:
                continue
            name_link = player_td.select_one("a[href*='/players/'], a[href*='sports.yahoo.com']")
            name = name_link.get_text(strip=True) if name_link else cell_text.split(" Player Note")[0]
            href = name_link["href"] if name_link else ""
            key_match = re.search(r"/players/(\d+)", href)
            team_match = _TEAM_LINK_RE.search(href)
            if key_match:
                player_key = key_match.group(1)
            elif team_match:
                player_key = "team:" + team_match.group(1).lower()
            else:
                player_key = re.sub(r"\W+", "-", name.lower())

            pos_match = _TEAM_POS_RE.search(cell_text)
            eligible = pos_match.group(1).split(",") if pos_match else []
            points_text = pts_td.get_text(strip=True) if pts_td else ""
            try:
                points = float(points_text)
            except ValueError:
                points = None

            rows.append(
                {
                    "week": week,
                    "team_key": team_key,
                    "player_key": player_key,
                    "player_name": name,
                    "position": eligible[0] if eligible else None,
                    "eligible_positions": ",".join(eligible),
                    "slot": slot,
                    "points": points,
                }
            )
    return rows


# --------------------------------------------------------------------------
# Fetch orchestration (writes to the same tables as src/fetch.py)
# --------------------------------------------------------------------------

def fetch_league_meta(scraper: YahooScraper, conn: sqlite3.Connection, expected_num_teams: int) -> dict[str, Any]:
    home = scraper.get("")
    current_week = parse_current_week(home)
    teams_page = scraper.get("/teams")
    team_rows = parse_teams(teams_page, scraper.league_id)
    num_teams = len(team_rows)

    if num_teams and num_teams != expected_num_teams:
        logger.warning(
            "!!! TEAM COUNT MISMATCH: site shows %s teams, config expected %s !!!",
            num_teams, expected_num_teams,
        )

    models.upsert(
        conn, "teams",
        [{k: v for k, v in r.items() if k != "faab_remaining"} for r in team_rows],
        ["team_key"],
    )
    meta = {"num_teams": num_teams, "current_week": current_week, "source": "scrape"}
    faab = {r["team_key"]: r["faab_remaining"] for r in team_rows if r["faab_remaining"] is not None}
    if faab:
        meta["faab_remaining"] = str(faab)
    for key, value in meta.items():
        models.set_meta(conn, key, value)
    logger.info("League meta (scraped): num_teams=%s current_week=%s", num_teams, current_week)
    return meta


def fetch_matchups_for_week(
    scraper: YahooScraper, conn: sqlite3.Connection, week: int, current_week: int, playoff_start_week: int
) -> int:
    soup = scraper.get(f"?matchup_week={week}&module=matchups")
    rows = parse_matchups(
        soup, scraper.league_id, week,
        is_complete=week < current_week,
        is_playoffs=week >= playoff_start_week,
    )
    count = models.upsert(conn, "matchups", rows, ["week", "team_key"])
    logger.info("Week %d: upserted %d matchup rows (scraped)", week, count)
    return count


def fetch_rosters_for_week(scraper: YahooScraper, conn: sqlite3.Connection, week: int) -> int:
    team_ids = [row[0] for row in conn.execute("SELECT team_id FROM teams ORDER BY team_id")]
    total = 0
    for team_id in team_ids:
        soup = scraper.get(f"/{team_id}?week={week}")
        rows = parse_roster(soup, str(team_id), week)
        # The page is the whole lineup for that team-week, so it replaces what
        # was stored: hand-entered 'manual:...' rows, and rows a re-scrape no
        # longer shows (a player keyed differently last time would otherwise
        # linger and count twice). An empty parse leaves the stored rows alone.
        if rows:
            conn.execute("DELETE FROM rosters WHERE week = ? AND team_key = ?", (week, str(team_id)))
        total += models.upsert(conn, "rosters", rows, ["week", "team_key", "player_key"])
    logger.info("Week %d: upserted %d roster rows (scraped)", week, total)
    return total


# --------------------------------------------------------------------------
# Transactions (adds/drops with FAAB bids, trades)
# --------------------------------------------------------------------------

SEASON_WEEK1_TUESDAY = datetime.date(2026, 9, 8)  # Tuesday before week 1 kickoff


def _txn_week(ts: datetime.datetime) -> int:
    """Map a transaction date to the NFL week it was made for (weeks roll on
    Tuesday). Clamped to [1, 17]."""
    days = (ts.date() - SEASON_WEEK1_TUESDAY).days
    return max(1, min(17, days // 7 + 1))


def _parse_txn_time(text: str) -> datetime.datetime | None:
    """'Oct 20, 2:06 pm' — the page omits the year; infer from the season
    (Aug-Dec = 2026, Jan onward = 2027)."""
    try:
        # The FAB Offers tab drops the space after the comma ('Dec 23,3:22 am').
        parsed = datetime.datetime.strptime(re.sub(r",\s*", ", ", text.strip()), "%b %d, %I:%M %p")
    except ValueError:
        return None
    year = 2026 if parsed.month >= 8 else 2027
    return parsed.replace(year=year)


# A transaction names a player by a /players/<id> link, or a defense by its
# /nfl/teams/<slug> link. Matching players only once dropped every DEF claim.
_TXN_LINK = "a[href*='/players/'], a[href*='/nfl/teams/']"


def _txn_player_key(link: Any) -> str:
    """/players/<id> for a player; defenses link to their team page and are
    keyed 'team:<slug>' to match the roster rows (same rule as parse_roster)."""
    key_match = re.search(r"/players/(\d+)", link["href"])
    if key_match:
        return key_match.group(1)
    team_match = _TEAM_LINK_RE.search(link["href"])
    if team_match:
        return "team:" + team_match.group(1).lower()
    return re.sub(r"\W+", "-", link.get_text(strip=True).lower())


def _txn_players(cell: Any) -> list[dict[str, Any]]:
    """Player blocks inside one transaction cell. Each block holds the player
    link plus either a source line ('Free Agent', 'Waivers ($12)') for adds or
    a destination line ('To Waivers') for drops."""
    players = []
    for block in cell.find_all(["div", "p"], recursive=False):
        link = block.select_one(_TXN_LINK)
        if link is None:
            continue
        pos_span = block.select_one("span.F-position")
        note = block.find("h6")
        note_text = note.get_text(" ", strip=True) if note else ""
        faab = re.search(r"\$(\d+)", note_text)
        players.append(
            {
                "player_key": _txn_player_key(link),
                "player_name": link.get_text(strip=True),
                "position": (pos_span.get_text(strip=True).split("-")[-1].strip() if pos_span else None),
                "move_type": "drop" if note_text.startswith("To ") else "add",
                "faab_spent": float(faab.group(1)) if faab else None,
            }
        )
    return players


def _txn_team(tr: Any, league_id: str) -> tuple[str | None, datetime.datetime | None]:
    team_link = tr.select_one(f"td.Ta-end a[href*='/f1/{league_id}/']")
    match = re.search(rf"/f1/{league_id}/(\d+)", team_link["href"]) if team_link else None
    ts_el = tr.select_one("span.F-timestamp")
    ts = _parse_txn_time(ts_el.get_text(strip=True)) if ts_el else None
    return (match.group(1) if match else None), ts


def parse_transactions(soup: BeautifulSoup, league_id: str) -> list[dict[str, Any]]:
    """One page of /transactions. Trades span two <tr>s sharing a rowspan
    icon; adds/drops are single rows that may hold both an added and a
    dropped player."""
    table = soup.select_one("table.Tst-transaction-table")
    if table is None:
        return []
    rows_out: list[dict[str, Any]] = []
    trs = table.find_all("tr")

    def emit(team_key, ts, txn_type, players, move_override=None):
        if not team_key or not ts:
            return
        for p in players:
            rows_out.append(
                {
                    # Keyed on date (not time): Yahoo renders times in the
                    # viewer's timezone, so the same event can show different
                    # clock times across fetches and would duplicate.
                    "transaction_key": f"{ts.date().isoformat()}-{team_key}",
                    "player_key": p["player_key"],
                    "type": txn_type,
                    "week": _txn_week(ts),
                    "timestamp": int(ts.timestamp()),
                    "team_key": team_key,
                    "player_name": p["player_name"],
                    "move_type": move_override or p["move_type"],
                    "faab_spent": p["faab_spent"],
                }
            )

    i = 0
    while i < len(trs):
        tr = trs[i]
        icon = tr.select_one("span.F-icon")
        if icon is None:
            i += 1
            continue
        if "F-trade" in (icon.get("class") or []):
            # This row and the next are the two sides of one trade; each
            # lists the players *received* by that row's team.
            for side in (tr, trs[i + 1] if i + 1 < len(trs) else None):
                if side is None:
                    continue
                team_key, ts = _txn_team(side, league_id)
                cell = next((td for td in side.find_all("td") if td.select_one(_TXN_LINK)), None)
                if cell is not None:
                    emit(team_key, ts, "trade", _txn_players(cell), move_override="trade-in")
            i += 2
            continue
        team_key, ts = _txn_team(tr, league_id)
        cell = next((td for td in tr.find_all("td") if td.select_one(_TXN_LINK)), None)
        if cell is not None:
            emit(team_key, ts, "add/drop", _txn_players(cell))
        i += 1
    return rows_out


_OFFER_RE = re.compile(r"\$(\d+)\s*\(([^)]*)\)")


def parse_faab_offers(soup: BeautifulSoup, league_id: str) -> list[dict[str, Any]]:
    """One page of /transactions?transactionsfilter=faab: each contested
    waiver claim with the winning bid and every losing bid. The all-
    transactions list only shows winners, so this is the one place a lost
    bid (e.g. $35 on a player who went for $45) is recorded.

    One row per bid: result 'won' or 'lost'; reason is Yahoo's note on a
    losing bid ('Lower Offer', 'Lower waiver priority', 'Invalid claim due
    to previous transaction')."""
    table = soup.select_one("table.Tst-transaction-table")
    if table is None:
        return []
    out: list[dict[str, Any]] = []
    for tr in table.find_all("tr"):
        cell = tr.select_one("td.No-pstart")
        link = cell.select_one(_TXN_LINK) if cell else None
        win = re.search(r"\$(\d+)", (cell.find("h6") or cell).get_text(" ", strip=True)) if link else None
        winner, ts = _txn_team(tr, league_id)
        if link is None or win is None or not winner or not ts:
            continue
        base = {
            # Date-keyed like transactions: Yahoo renders times in the
            # viewer's timezone, so clock times vary between fetches.
            "transaction_key": f"{ts.date().isoformat()}-{_txn_player_key(link)}",
            "player_key": _txn_player_key(link),
            "player_name": link.get_text(strip=True),
            "week": _txn_week(ts),
            "timestamp": int(ts.timestamp()),
        }
        out.append({**base, "team_key": winner, "bid": float(win.group(1)), "result": "won", "reason": None})
        for p in cell.select("div.Mtop-med p"):
            team_link = p.select_one(f"a[href*='/f1/{league_id}/']")
            team = re.search(rf"/f1/{league_id}/(\d+)", team_link["href"]) if team_link else None
            bid = _OFFER_RE.search(p.get_text(" ", strip=True))
            if team and bid:
                out.append({**base, "team_key": team.group(1), "bid": float(bid.group(1)),
                            "result": "lost", "reason": bid.group(2).strip()})
    return out


TXN_MAX_PAGES = 80  # safety cap only: 2,000 rows; a full season is ~25 pages


def fetch_transactions(
    scraper: YahooScraper, conn: sqlite3.Connection, max_pages: int = TXN_MAX_PAGES, full: bool = False
) -> int:
    """Walk the paginated transactions list (newest first, 25 per page) back
    to week 1, stopping at the first empty page. An incremental run (full=False)
    also stops once a page yields only rows already stored; a backfill
    (full=True) always reads to the end so a gap in older pages gets filled.
    Stops, too, if Yahoo re-serves the previous page for an out-of-range offset."""
    total = 0
    prev_keys: set | None = None
    for page in range(max_pages):
        offset = page * 25
        path = f"/transactions?transactionsfilter=all&count={offset}" if offset else "/transactions"
        rows = parse_transactions(scraper.get(path), scraper.league_id)
        if not rows:
            break
        keys = {(r["transaction_key"], r["player_key"], r["move_type"]) for r in rows}
        if keys == prev_keys:
            break
        prev_keys = keys
        if page == 0:
            # Hand-entered rows (type 'manual', entered while scraping was
            # blocked) give way to Yahoo's own once the list is readable.
            conn.execute("DELETE FROM transactions WHERE type = 'manual'")
        existing = {
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT transaction_key, player_key, move_type FROM transactions"
            )
        }
        new = [r for r in rows if (r["transaction_key"], r["player_key"], r["move_type"]) not in existing]
        total += models.upsert(conn, "transactions", rows, ["transaction_key", "player_key", "move_type"])
        if not new and page > 0 and not full:
            break
    else:
        logger.warning("Transactions: stopped at the %d-page cap; older rows may be missing", max_pages)
    logger.info("Upserted %d transaction rows (scraped)", total)
    return total


# --------------------------------------------------------------------------
# Draft results (static after draft day)
# --------------------------------------------------------------------------

def parse_draft(soup: BeautifulSoup, team_name_to_key: dict[str, str]) -> list[dict[str, Any]]:
    """/draftresults: one table per round; rows are pick, player, team name.
    Teams are matched by their *current* display name."""
    picks: list[dict[str, Any]] = []
    overall = 0
    round_no = 0
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        header = rows[0].get_text(" ", strip=True) if rows else ""
        m = re.match(r"Round (\d+)", header)
        if not m:
            continue
        round_no = int(m.group(1))
        for tr in rows[1:]:
            link = tr.select_one("td.player a[href*='/players/']")
            team_td = tr.select_one("td.last")
            pick_td = tr.select_one("td.first")
            if link is None or team_td is None:
                continue
            overall += 1
            key_match = re.search(r"/players/(\d+)", link["href"])
            pos_span = tr.select_one("td.player span")
            pos = None
            if pos_span:
                pm = re.search(r"-\s*([A-Z]{1,3})", pos_span.get_text(strip=True))
                pos = pm.group(1) if pm else None
            team_name = (team_td.get("title") or team_td.get_text(strip=True)).strip()
            picks.append(
                {
                    "overall": overall,
                    "round": round_no,
                    "pick": int(re.sub(r"\D", "", pick_td.get_text(strip=True)) or 0) if pick_td else 0,
                    "team_key": team_name_to_key.get(team_name),
                    "player_key": key_match.group(1) if key_match else None,
                    "player_name": link.get_text(strip=True),
                    "position": pos,
                }
            )
    return [p for p in picks if p["team_key"]]


def fetch_draft(scraper: YahooScraper, conn: sqlite3.Connection) -> int:
    """One-time pull; skipped once picks are stored (the draft never changes)."""
    existing = conn.execute("SELECT COUNT(*) FROM draft_picks").fetchone()[0]
    if existing:
        return 0
    name_to_key = {name: key for key, name in conn.execute("SELECT team_key, name FROM teams")}
    picks = parse_draft(scraper.get("/draftresults"), name_to_key)
    count = models.upsert(conn, "draft_picks", picks, ["overall"])
    logger.info("Stored %d draft picks (scraped)", count)
    return count
