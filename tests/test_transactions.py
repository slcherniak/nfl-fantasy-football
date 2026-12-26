"""Parser tests for the transactions scraper (fixture mirrors the live DOM)."""

import pytest
from bs4 import BeautifulSoup

from src.scrape import _txn_week, parse_transactions
import datetime

LEAGUE = "392520"

TXN_HTML = f"""
<table class="Table Tst-transaction-table">
<tr>
  <td class="Grid-u-1-12 Ta-c"><span class="F-icon F-positive" title="Added Player"></span></td>
  <td class="Fill-x No-pstart" colspan="2">
    <div class="Pbot-xs">
      <a href="https://sports.yahoo.com/nfl/players/40000" target="sports">Hot Waiver Guy</a>
      <span class="F-position Fz-xxs">Det - RB</span>
      <h6 class="F-shade Fz-xxs">Waivers ($37)</h6></div>
    <div class="Pbot-xs">
      <a href="https://sports.yahoo.com/nfl/players/40001" target="sports">Cold Bench Guy</a>
      <span class="F-position Fz-xxs">Mia - WR</span>
      <h6 class="F-shade Fz-xxs"> To Waivers</h6></div>
  </td>
  <td class="Ta-end"><div><span class="Grid-u">
      <a class="Tst-team-name" href="https://football.fantasysports.yahoo.com/f1/{LEAGUE}/10">The Backdoor Bandits</a>
      <span class="Block F-timestamp Fz-xxs Nowrap">Sep 24, 9:15 am</span></span></div></td>
</tr>
<tr>
  <td class="Grid-u-1-12 Pstart-xl Ta-c" rowspan="2"><span class="F-icon Fz-xl F-trade"></span></td>
  <td class="No-pstart"><p>
    <a href="https://sports.yahoo.com/nfl/players/31868" target="sports">Deebo Samuel Sr.</a>
    <span class="F-position Fz-xxs">SF - WR</span></p></td>
  <td class="Fz-xxs">Traded to</td>
  <td class="Ta-end"><div><span class="Grid-u">
      <a href="https://football.fantasysports.yahoo.com/f1/{LEAGUE}/10">The Backdoor Bandits</a>
      <span class="Block F-timestamp Fz-xxs Nowrap">Oct 17, 3:33 pm</span></span></div></td>
</tr>
<tr>
  <td class="No-pstart"><p>
    <a href="https://sports.yahoo.com/nfl/players/30199" target="sports">Travis Kelce</a>
    <span class="F-position Fz-xxs">KC - TE</span></p><p>
    <a href="https://sports.yahoo.com/nfl/players/33313" target="sports">Rachaad White</a>
    <span class="F-position Fz-xxs">TB - RB</span></p></td>
  <td class="Fz-xxs">Traded to</td>
  <td class="Ta-end"><div><span class="Grid-u">
      <a href="https://football.fantasysports.yahoo.com/f1/{LEAGUE}/5">LUMI</a>
      <span class="Block F-timestamp Fz-xxs Nowrap">Oct 17, 3:33 pm</span></span></div></td>
</tr>
</table>
"""


class TestParseTransactions:
    @pytest.fixture
    def rows(self):
        return parse_transactions(BeautifulSoup(TXN_HTML, "lxml"), LEAGUE)

    def test_add_drop_row(self, rows):
        adds = [r for r in rows if r["move_type"] == "add"]
        drops = [r for r in rows if r["move_type"] == "drop"]
        assert len(adds) == 1 and len(drops) == 1
        add = adds[0]
        assert add["player_name"] == "Hot Waiver Guy"
        assert add["player_key"] == "40000"
        assert add["faab_spent"] == 37.0
        assert add["team_key"] == "10"
        assert add["week"] == 3           # Sep 24, 2026 falls in week 3
        assert drops[0]["player_name"] == "Cold Bench Guy"
        assert drops[0]["faab_spent"] is None

    def test_trade_sides(self, rows):
        trade = [r for r in rows if r["move_type"] == "trade-in"]
        assert len(trade) == 3
        by_team = {}
        for r in trade:
            by_team.setdefault(r["team_key"], []).append(r["player_name"])
        assert by_team["10"] == ["Deebo Samuel Sr."]
        assert sorted(by_team["5"]) == ["Rachaad White", "Travis Kelce"]
        assert all(r["week"] == 6 for r in trade)  # Oct 17, 2026 -> week 6

    def test_idempotent_keys(self, rows):
        keys = [(r["transaction_key"], r["player_key"], r["move_type"]) for r in rows]
        assert len(keys) == len(set(keys))


DEF_TXN_HTML = f"""
<table class="Table Tst-transaction-table">
<tr>
  <td class="Grid-u-1-12 Ta-c"><span class="F-icon F-positive" title="Added Player"></span></td>
  <td class="Fill-x No-pstart" colspan="2">
    <div class="Pbot-xs">
      <a href="https://sports.yahoo.com/nfl/teams/mia/" target="sports">Dolphins</a>
      <span class="F-position Fz-xxs">Mia - DEF</span>
      <h6 class="F-shade Fz-xxs">$12 Waiver</h6></div>
    <div class="Pbot-xs">
      <a href="https://sports.yahoo.com/nfl/teams/cleveland/" target="sports">Browns</a>
      <span class="F-position Fz-xxs">Cle - DEF</span>
      <h6 class="F-shade Fz-xxs"> To Waivers</h6></div>
  </td>
  <td class="Ta-end"><div><span class="Grid-u">
      <a class="Tst-team-name" href="https://football.fantasysports.yahoo.com/f1/{LEAGUE}/5">LUMI</a>
      <span class="Block F-timestamp Fz-xxs Nowrap">Dec 10, 3:45 am</span></span></div></td>
</tr>
</table>
"""


def test_defense_claims_are_kept():
    """A DEF links to its team page, not /players/<id>. The parser once
    matched only player links, so every defense add, drop and FAAB bid
    vanished from the log (2021: Liam's $9 / $10 / $12 DEF claims)."""
    rows = parse_transactions(BeautifulSoup(DEF_TXN_HTML, "lxml"), LEAGUE)
    by_move = {r["move_type"]: r for r in rows}
    assert set(by_move) == {"add", "drop"}
    assert by_move["add"]["player_key"] == "team:mia"       # matches roster keys
    assert by_move["add"]["player_name"] == "Dolphins"
    assert by_move["add"]["faab_spent"] == 12.0
    assert by_move["add"]["team_key"] == "5"
    assert by_move["drop"]["player_key"] == "team:cleveland"
    assert by_move["drop"]["faab_spent"] is None


class TestTxnWeek:
    def test_clamps_and_maps(self):
        assert _txn_week(datetime.datetime(2026, 9, 9)) == 1    # Wed before week 1
        assert _txn_week(datetime.datetime(2026, 9, 16)) == 2   # Wed of week 2
        assert _txn_week(datetime.datetime(2026, 8, 20)) == 1   # preseason clamps to 1
        assert _txn_week(datetime.datetime(2027, 1, 30)) == 17  # post-season clamps


def test_scrape_replaces_hand_entered_transactions(tmp_path):
    """Rows typed 'manual' are cleared once a real transactions page parses;
    an empty or unreadable first page leaves them alone."""
    from src import models
    from src.scrape import fetch_transactions

    conn = models.connect(tmp_path / "t.db")
    manual = {"transaction_key": "2026-11-29-1", "player_key": "manual:drew-stevens", "type": "manual",
              "week": 12, "timestamp": 0, "team_key": "1", "player_name": "Drew Stevens",
              "move_type": "add", "faab_spent": None}
    models.upsert(conn, "transactions", [manual], ["transaction_key", "player_key", "move_type"])

    class Stub:
        league_id = "392520"
        def __init__(self, html): self.html = html
        def get(self, path): return BeautifulSoup(self.html, "lxml")

    fetch_transactions(Stub("<html></html>"), conn, max_pages=1)
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE type='manual'").fetchone()[0] == 1

    fetch_transactions(Stub(TXN_HTML), conn, max_pages=1)
    assert conn.execute("SELECT COUNT(*) FROM transactions WHERE type='manual'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] > 0


def _add_page(day: int) -> str:
    """One transactions page holding a single add/drop on Oct `day`."""
    return f"""
<table class="Table Tst-transaction-table"><tr>
  <td class="Grid-u-1-12 Ta-c"><span class="F-icon F-positive" title="Added Player"></span></td>
  <td class="Fill-x No-pstart" colspan="2">
    <div class="Pbot-xs"><a href="https://sports.yahoo.com/nfl/players/{50000 + day}" target="sports">Guy {day}</a>
      <span class="F-position Fz-xxs">Det - RB</span><h6 class="F-shade Fz-xxs">Free Agent</h6></div></td>
  <td class="Ta-end"><div><span class="Grid-u">
      <a class="Tst-team-name" href="https://football.fantasysports.yahoo.com/f1/{LEAGUE}/3">Team</a>
      <span class="Block F-timestamp Fz-xxs Nowrap">Oct {day}, 9:15 am</span></span></div></td>
</tr></table>"""


class _PagedStub:
    """Serves `n_pages` distinct pages by offset, then empty pages (or, with
    repeat_last, Yahoo-style re-serving of the last page)."""
    league_id = LEAGUE

    def __init__(self, n_pages: int, repeat_last: bool = False):
        self.n_pages, self.repeat_last, self.calls = n_pages, repeat_last, 0

    def get(self, path):
        self.calls += 1
        page = int(path.split("count=")[1]) // 25 if "count=" in path else 0
        if page >= self.n_pages:
            if not self.repeat_last:
                return BeautifulSoup("<html></html>", "lxml")
            page = self.n_pages - 1
        return BeautifulSoup(_add_page(page + 1), "lxml")


def _adds(conn):
    return conn.execute("SELECT COUNT(*) FROM transactions WHERE move_type='add'").fetchone()[0]


def test_transactions_walk_past_twelve_pages(tmp_path):
    """Regression: a 12-page cap dropped weeks 1-4 by late season."""
    from src import models
    from src.scrape import fetch_transactions

    conn = models.connect(tmp_path / "t.db")
    stub = _PagedStub(20)
    fetch_transactions(stub, conn)
    assert _adds(conn) == 20
    assert stub.calls == 21          # 20 pages + the empty one that ends the walk


def test_transactions_stop_when_yahoo_repeats_a_page(tmp_path):
    from src import models
    from src.scrape import fetch_transactions

    conn = models.connect(tmp_path / "t.db")
    stub = _PagedStub(5, repeat_last=True)
    fetch_transactions(stub, conn, full=True)
    assert _adds(conn) == 5
    assert stub.calls == 6           # the repeated page is read once, then the walk stops


def test_backfill_fills_gaps_incremental_stops_early(tmp_path):
    """Incremental runs stop at already-stored rows; a backfill reads to the
    end, so older pages missing from the database get filled."""
    from src import models
    from src.scrape import fetch_transactions

    conn = models.connect(tmp_path / "t.db")
    fetch_transactions(_PagedStub(3), conn)          # only the 3 newest pages stored
    stub = _PagedStub(10)
    fetch_transactions(stub, conn)                   # incremental: pages 0-1 known -> stop
    assert _adds(conn) == 3 and stub.calls == 2
    fetch_transactions(_PagedStub(10), conn, full=True)
    assert _adds(conn) == 10


# Mirrors the live FAB Offers tab (/transactions?transactionsfilter=faab),
# 2021: Amon-Ra went for $45 over Liam's $35; a $0 tie lost on priority.
FAAB_LEAGUE = "319732"
FAAB_HTML = f"""
<table class="Table Tst-transaction-table">
<tr>
 <td class="Grid-u-1-12 Pstart-xl Px-lg Py-med"><span class="F-icon Fz-lg Cur-h" title="FAAB Outbid"></span></td>
 <td class="No-pstart">
  <a href="https://sports.yahoo.com/nfl/players/33500" target="sports">Amon-Ra St. Brown</a>
  <span class="F-position Fz-xxs">Det - WR</span>
  <h6 class="F-shade">$45 Winning Offer</h6>
  <div class="Mtop-med Fz-xxs">
   <p><a href="https://football.fantasysports.yahoo.com/2021/f1/{FAAB_LEAGUE}/5">Scordarrelle PaTDerSZN</a> $35 (Lower Offer)</p>
   <p><a href="https://football.fantasysports.yahoo.com/2021/f1/{FAAB_LEAGUE}/7">The Illuminajee</a> $30 (Lower Offer)</p>
  </div>
 </td>
 <td class="Fz-xxs">Awarded To:</td>
 <td class="Ta-end"><div class="Grid-h-top Nowrap Ptop-med"><span class="Grid-u">
   <a href="https://football.fantasysports.yahoo.com/2021/f1/{FAAB_LEAGUE}/12">Hennessy Ruggs</a>
   <span class="Block F-timestamp Nowrap">Dec 23,3:22 am</span></span></div></td>
</tr>
<tr>
 <td class="Grid-u-1-12 Pstart-xl Px-lg Py-med"><span class="F-icon Fz-lg Cur-h" title="FAAB Outbid"></span></td>
 <td class="No-pstart">
  <a href="https://sports.yahoo.com/nfl/teams/miami/" target="sports">Dolphins</a>
  <span class="F-position Fz-xxs">Mia - DEF</span>
  <h6 class="F-shade">$0 Winning Offer</h6>
  <div class="Mtop-med Fz-xxs">
   <p><a href="https://football.fantasysports.yahoo.com/2021/f1/{FAAB_LEAGUE}/10">Wayne Enterprises®</a> $0 (Lower waiver priority)</p>
  </div>
 </td>
 <td class="Fz-xxs">Awarded To:</td>
 <td class="Ta-end"><div class="Grid-h-top Nowrap Ptop-med"><span class="Grid-u">
   <a href="https://football.fantasysports.yahoo.com/2021/f1/{FAAB_LEAGUE}/5">Scordarrelle PaTDerSZN</a>
   <span class="Block F-timestamp Nowrap">Dec 10,3:45 am</span></span></div></td>
</tr>
</table>
"""


def test_faab_offers_keep_losing_bids():
    from src.scrape import parse_faab_offers
    rows = parse_faab_offers(BeautifulSoup(FAAB_HTML, "lxml"), FAAB_LEAGUE)
    amon = [(r["team_key"], r["bid"], r["result"], r["reason"]) for r in rows if r["player_key"] == "33500"]
    assert amon == [("12", 45.0, "won", None), ("5", 35.0, "lost", "Lower Offer"), ("7", 30.0, "lost", "Lower Offer")]
    dst = [r for r in rows if r["player_key"] == "team:miami"]
    assert [(r["team_key"], r["result"], r["reason"]) for r in dst] == [
        ("5", "won", None), ("10", "lost", "Lower waiver priority")]
    # 'Dec 23,3:22 am' (no space after the comma) still parses to a date.
    assert {r["transaction_key"] for r in rows} == {"2026-12-23-33500", "2026-12-10-team:miami"}
