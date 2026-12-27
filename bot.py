"""Live near-certain carry bot for predicted-predictions-week-01 (Python 3.12, stdlib only).

UPDATED STRATEGY (1000x win research, 27 Dec 2026 — overrides the starter lock):
- Sizing: 0.5% for the first 2 fills, then 0.5-1% standard. 1% only for
  p <= 0.98 resolving within 48h. Never 2% on a first fill, never on p=0.99.
  One failed resolution at >=1% cripples the entry; FREEZE all new fills after
  ANY failed resolution (equity-based detection, persisted in state.json).
- Prefer p=0.97; p=0.98 at 0.5-1%; AVOID p=0.99 (breakeven failure prob only
  0.31% — nearly worthless). Never buy p < 0.95. Selection is the whole game:
  true odds must beat market odds by ~20-40%.
- Fees are NOT zero: fee = 0.05 x qty x p x (1-p) per fill. Every fill must
  clear a fee-aware net-profit check (>= $5 at 0.5% size) or it is skipped.
- NEVER run the starter auto-pick (0.15-0.85 picks, ending >=8 days out,
  momentum sell — the exact behaviour that killed the bottom-10 entries).
  TRADE_SYMBOLS is explicit (seed list vetted by research) plus a daily
  rescan of predicted.gg's key-gated instrument list intersected with
  Polymarket Gamma, restricted to crypto dip/above strikes with >=10%
  cushion and a description denylist. No other auto-picking.
- Thesis-break sell: if a held contract's mid falls below 0.90, sell it to
  cap the loss (-$80 beats a -$980 NO resolution).
- Steer by the RULES MPPM formula (rf = 0.00011727/day), never by the
  venue's displayed mppm (~10x worse) or the dev-board number (T=2 vs T=8).
- Fill plan: 2/day x 6 days, 27 Dec-1 Jan, 12 fills total, 10-fill gate
  banked by 31 Dec. Resolutions spread 1-2/day; prefer 27-30 Dec; avoid
  2 Jan resolutions (0 splits left to earn back a failure).

Runs on your own infrastructure during the seven-day race window, tagging every
order with client_order_id "mf1.<commit8>.<n>" for repo-to-tape attribution.

Uses real predicted.gg OpenAPI endpoints only: GET /v1/account, GET /v1/positions,
GET /v1/instruments, GET /v1/agents/{handle}/window (public, no key) and
POST /v1/orders (asset_class="prediction", time_in_force="gtc"). Prices come
from Polymarket's public API, with no key. predicted.gg sends no market prices.

State persists under STATE_DIR (default ./runtime-state): bot-state.json
(counters), state.json (orders/fills/frozen/daily closes), heartbeat.log
(one line per cycle). Never commit state files (see .gitignore).

Required environment variables (never commit keys):
  CT_API_KEY                       API key for your bound predicted.gg agent
  RACE_COMMIT8                     First 8 hex chars of your submitted git commit SHA
Optional environment variables:
  TRADE_SYMBOLS                    Comma-separated symbols (seed list; rescan appends)
  POLL_INTERVAL_SEC                Seconds between strategy ticks (default "120")
  MAX_BUYS_TOTAL                   Max buys over the whole race (default "12")
  MAX_BUYS_PER_DAY                 Max buys per UTC day (default "2")
  STATE_DIR                        Where the bot keeps state (default "./runtime-state")
  ONCE                             Set to "1" to run one cycle and exit
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$", re.IGNORECASE)
ASSET_CLASS = "prediction"
TIME_IN_FORCE = "gtc"
USER_AGENT = "predicted-predictions-week-01-starter"
UNIT_MULTIPLIER = 1
QTY_DECIMALS = 2
RACE_END_TS = datetime(2027, 1, 2, 23, 47, tzinfo=timezone.utc).timestamp()
RACE_START_TS = datetime(2026, 12, 26, 23, 47, tzinfo=timezone.utc).timestamp()
TRADED_SUFFIX = "_YES.POLYMARKET"
# Carry band on the book mid (0.965 floor is the documented edge tolerance for
# wide-spread NO contracts whose ASK is what we actually pay; ask cap 0.985).
PICK_MIN_PRICE = 0.965
PICK_MAX_PRICE = 0.99
ASK_MAX = 0.985
PICK_MAX_SPREAD = 0.05
MIN_SECONDS_TO_END = 1800
DAY_SEC = 86_400
MARKETS_READ = 1000
LOOKUP_SEC = 900
# Sizing (fractions of equity).
FIRST_FILL_FRAC = 0.005
STD_FRAC = 0.005
RAISED_FRAC = 0.01
MAX_OPEN_FRAC = 0.24
# Freeze / stop thresholds.
DAILY_HALT_FRAC = 0.005       # halt new entries if equity falls 0.5% vs yesterday's close
FREEZE_DRAWDOWN_FRAC = 0.02   # stop everything at -2% cumulative
THESIS_BREAK_MID = 0.90       # sell a held contract whose mid falls below this
MIN_NET_PROFIT_USD = 5.0      # fee-aware net profit required per fill at 0.5% size
# Description denylist (F1): fallback clauses / undefined terms.
DENY_PHRASES = (
    "consensus of credible reporting",
    "credible reporting",
    "preponderance of evidence",
    "consensus of reporting",
)
DENY_QUESTION_WORDS = ("suit", "invade", "permanent", "declassif", "involved", "qualifies")


def required_env(*names: str) -> str:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    raise RuntimeError(f"Missing required environment variable: {' or '.join(names)}")


def api_json(base_url: str, api_key: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """predicted.gg call with Retry-After handling (429/503 retried once)."""
    url = f"{base_url.rstrip('/')}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    method = "GET" if payload is None else "POST"
    last_exc: Exception | None = None
    for attempt in range(2):
        req = Request(
            url,
            data=data,
            method=method,
            headers={
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        try:
            with urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            last_exc = RuntimeError(f"HTTP {exc.code} {path}: {body[:400]}")
            if exc.code in (429, 503) and attempt == 0:
                retry = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = min(30.0, max(1.0, float(retry))) if retry else 5.0
                except ValueError:
                    delay = 5.0
                time.sleep(delay)
                continue
            raise last_exc from exc
    raise last_exc  # pragma: no cover - loop always raises or returns


def fetch_json(url: str, payload: Any = None, timeout: int = 60) -> Any:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    with urlopen(Request(url, data=data, headers=headers), timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def floor_qty(qty: float) -> str:
    scale = 10**QTY_DECIMALS
    return f"{math.floor(qty * scale + 1e-9) / scale:.{QTY_DECIMALS}f}"


@dataclass
class PositionInfo:
    qty: float = 0.0
    qty_text: str = "0"


@dataclass
class Contract:
    symbol: str
    token: str
    volume: float
    ends_at: float


@dataclass
class CarryCounters:
    seq: int = 0
    buys_total: int = 0
    buys_by_day: dict[str, int] = field(default_factory=dict)


@dataclass
class BotState:
    base_url: str
    api_key: str
    commit8: str
    symbols: list[str]
    max_buys_total: int
    max_buys_per_day: int
    state_dir: Path
    counters: CarryCounters
    tokens: dict[str, str] = field(default_factory=dict)
    ends_at: dict[str, float] = field(default_factory=dict)
    next_lookup: float = 0.0
    next_rescan: float = 0.0
    poll_sec: int = 120
    frozen: bool = False
    stopped: bool = False
    sold: set[str] = field(default_factory=set)
    orders: list[dict[str, Any]] = field(default_factory=list)
    daily_close: dict[str, float] = field(default_factory=dict)


def state_paths(state_dir: Path) -> dict[str, Path]:
    state_dir.mkdir(parents=True, exist_ok=True)
    return {
        "counters": state_dir / "bot-state.json",
        "state": state_dir / "state.json",
        "heartbeat": state_dir / "heartbeat.log",
        "stopped": state_dir / "STOPPED",
    }


def load_counters(path: Path) -> CarryCounters:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return CarryCounters(
            seq=int(doc.get("seq") or 0),
            buys_total=int(doc.get("buys_total") or 0),
            buys_by_day={str(k): int(v) for k, v in (doc.get("buys_by_day") or {}).items()},
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return CarryCounters()


def save_counters(path: Path, counters: CarryCounters) -> None:
    path.write_text(
        json.dumps(
            {"seq": counters.seq, "buys_total": counters.buys_total, "buys_by_day": counters.buys_by_day},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def load_rich_state(path: Path) -> dict[str, Any]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_rich_state(path: Path, state: BotState) -> None:
    doc = {
        "commit8": state.commit8,
        "seq_last": state.counters.seq,
        "buys_total": state.counters.buys_total,
        "buys_by_day": state.counters.buys_by_day,
        "frozen": state.frozen,
        "stopped": state.stopped,
        "sold": sorted(state.sold),
        "symbols": state.symbols,
        "orders": state.orders[-100:],
        "daily_close": state.daily_close,
    }
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def heartbeat(paths: dict[str, Path], **fields: Any) -> None:
    line = json.dumps({"ts": datetime.now(timezone.utc).isoformat(), **fields}, ensure_ascii=False)
    with open(paths["heartbeat"], "a", encoding="utf-8") as f:
        f.write(line + "\n")


def contract_symbol(slug: str, side: str, token: str) -> str:
    suffix = f"_{side}.POLYMARKET"
    name = re.sub(r"[^A-Z0-9]+", "_", slug.upper()).strip("_")
    room = 64 - len(suffix)
    if len(name) > room:
        digest = hashlib.sha256(f"{name}:{token}".encode("utf-8")).hexdigest()[:8].upper()
        name = f"{name[: room - 9].rstrip('_')}_{digest}"
    return name + suffix


def find_contracts(symbols: list[str]) -> dict[str, Contract]:
    wanted = set(symbols)
    found: dict[str, Contract] = {}
    for offset in range(0, MARKETS_READ, 100):
        markets = fetch_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
        )
        for market in markets:
            tokens = market.get("positionIds" if market.get("version") == "v2" else "clobTokenIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if not market.get("slug") or len(tokens) != 2:
                continue
            for side, token in zip(("YES", "NO"), tokens):
                symbol = contract_symbol(market["slug"], side, token)
                if symbol in wanted:
                    ends_at = datetime.fromisoformat(market["endDate"]).timestamp() if market.get("endDate") else 0.0
                    found[symbol] = Contract(symbol, token, float(market.get("volume24hr") or 0.0), ends_at)
        if len(markets) < 100 or len(found) == len(wanted):
            break
    return found


def gamma_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    """Fallback price source: Polymarket Gamma outcomePrices (mid only).

    CLOB /books times out from this VM (70s+, HTTP 000 on 27 Dec 04:31 UTC;
    it worked once at ~04:05 UTC, so it is intermittent). Gamma answers in
    <1s. The predicted.gg fill price is its own venue's book anyway, so the
    Polymarket mid is only a pick proxy — bid=ask=mid is a fair proxy here
    (the mapped book showed ask ~ mid + 0.002)."""
    if not tokens:
        return {}
    wanted = set(tokens)
    books: dict[str, tuple[float, float]] = {}
    for offset in range(0, MARKETS_READ, 100):
        markets = fetch_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
        )
        for market in markets:
            toks = market.get("clobTokenIds") or market.get("positionIds") or []
            if isinstance(toks, str):
                toks = json.loads(toks)
            prices = market.get("outcomePrices") or []
            if isinstance(prices, str):
                try:
                    prices = json.loads(prices)
                except Exception:
                    prices = []
            if len(toks) != 2 or len(prices) != 2:
                continue
            for tok, p in zip(toks, prices):
                if tok in wanted:
                    mid = float(p)
                    books[tok] = (mid, mid)
        if len(markets) < 100 or len(books) == len(wanted):
            break
    return books


def fetch_books(tokens: list[str]) -> dict[str, tuple[float, float]]:
    if not tokens:
        return {}
    try:
        books: dict[str, tuple[float, float]] = {}
        for doc in fetch_json("https://clob.polymarket.com/books", [{"token_id": t} for t in tokens], timeout=15):
            bids = [float(level["price"]) for level in doc.get("bids") or []]
            asks = [float(level["price"]) for level in doc.get("asks") or []]
            if bids and asks:
                books[doc["asset_id"]] = (max(bids), min(asks))
        if books:
            return books
    except Exception as exc:
        print(f"[{datetime.now(timezone.utc).isoformat()}] CLOB books failed, Gamma fallback: {exc}", file=sys.stderr)
    return gamma_books(tokens)


def fetch_public_prices(state: BotState, symbols: list[str]) -> dict[str, float]:
    unknown = [s for s in symbols if s not in state.tokens]
    if unknown and time.time() >= state.next_lookup:
        found = find_contracts(unknown)
        state.tokens.update({s: c.token for s, c in found.items()})
        state.ends_at.update({s: c.ends_at for s, c in found.items()})
        state.next_lookup = time.time() + LOOKUP_SEC
    books = fetch_books([state.tokens[s] for s in symbols if s in state.tokens])
    return {s: sum(books[state.tokens[s]]) / 2.0 for s in symbols if state.tokens.get(s) in books}


def fee_for(qty: float, price: float) -> float:
    """predicted.gg prediction fill fee: 0.05 x qty x p x (1-p)."""
    return 0.05 * qty * price * (1.0 - price)


def net_profit(notional: float, price: float) -> float:
    """Fee-aware expected profit if the contract resolves in our favour."""
    qty = notional / price if price > 0 else 0.0
    return qty * (1.0 - price) - fee_for(qty, price)


def btc_spot_usd() -> float | None:
    try:
        doc = fetch_json("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd", timeout=15)
        return float(doc["bitcoin"]["usd"])
    except Exception:
        return None


def rescan_carry(state: BotState) -> list[str]:
    """Daily rescan: predicted.gg listed instruments x Gamma, restricted to
    crypto dip/above strikes with >=10% cushion + the description denylist.
    Returns newly eligible symbols (in-window first). Never picks the starter's
    0.15-0.85 auto-pick universe."""
    listed: list[str] = []
    cursor = ""
    while True:
        path = "/v1/instruments?asset_class=prediction&resolution_status=open&limit=500"
        page = api_json(state.base_url, state.api_key, f"{path}&cursor={quote(cursor, safe='')}" if cursor else path)
        listed += [i["symbol"] for i in page["items"] if i["tradable"] and not i.get("close_only")]
        cursor = page.get("next_cursor") if page.get("has_more") else ""
        if not cursor:
            break
    listed_set = set(listed)
    now = time.time()
    btc = btc_spot_usd()
    new_syms: list[str] = []
    for offset in range(0, MARKETS_READ, 100):
        markets = fetch_json(
            "https://gamma-api.polymarket.com/markets?active=true&closed=false"
            f"&end_date_min={datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}"
            "&end_date_max=2027-01-07T23:59:59Z"
            f"&order=volume24hr&ascending=false&limit=100&offset={offset}"
        )
        for market in markets:
            slug = str(market.get("slug") or "")
            question = str(market.get("question") or "")
            desc = str(market.get("description") or "").lower()
            if any(p in desc for p in DENY_PHRASES):
                continue
            qlow = question.lower()
            if any(re.search(rf"\b{re.escape(w)}", qlow) for w in DENY_QUESTION_WORDS):
                continue
            # Only crypto dip/above strikes are rescan-eligible (single-source,
            # threshold wording). Everything else needs human vetting.
            strike = None
            side_needed = None
            m = re.search(r"dip to \$?([\d,]+)", question, re.IGNORECASE)
            if m:
                strike = float(m.group(1).replace(",", ""))
                side_needed = "NO"
            else:
                m = re.search(r"above \$?([\d,]+)", question, re.IGNORECASE)
                if m:
                    strike = float(m.group(1).replace(",", ""))
                    side_needed = "YES"
            if strike is None or side_needed is None or btc is None:
                continue
            if btc < 1.10 * strike:
                continue  # cushion < 10%: reject (F2)
            tokens = market.get("clobTokenIds") or market.get("positionIds") or []
            if isinstance(tokens, str):
                tokens = json.loads(tokens)
            if len(tokens) != 2:
                continue
            ends_at = datetime.fromisoformat(market["endDate"]).timestamp() if market.get("endDate") else 0.0
            if not (now + MIN_SECONDS_TO_END < ends_at):
                continue
            for side, token in zip(("YES", "NO"), tokens):
                if side != side_needed:
                    continue
                sym = contract_symbol(slug, side, token)
                if sym in listed_set and sym not in state.symbols and sym not in new_syms:
                    new_syms.append(sym)
        if len(markets) < 100:
            break
    return new_syms


def place_order(state: BotState, symbol: str, side: str, notional: float | None, qty_text: str | None) -> dict[str, Any]:
    state.counters.seq += 1
    client_order_id = f"mf1.{state.commit8}.{state.counters.seq}"
    order_request: dict[str, Any] = {
        "client_order_id": client_order_id,
        "symbol": symbol,
        "asset_class": ASSET_CLASS,
        "side": side,
        "type": "market",
        "time_in_force": TIME_IN_FORCE,
    }
    if notional is not None:
        order_request["notional"] = f"{notional:.2f}"
    if qty_text is not None:
        order_request["qty"] = qty_text
    accepted = api_json(state.base_url, state.api_key, "/v1/orders", payload=order_request)
    accepted_order = accepted.get("order") if isinstance(accepted.get("order"), dict) else {}
    accepted_receipt = accepted.get("receipt") if isinstance(accepted.get("receipt"), dict) else {}
    rec = {
        "client_order_id": client_order_id,
        "symbol": symbol,
        "side": side,
        "notional": order_request.get("notional"),
        "qty": qty_text,
        "order_id": accepted_receipt.get("order_id") or accepted_order.get("id") or "",
        "status": accepted_order.get("status", "accepted"),
        "placed_at": datetime.now(timezone.utc).isoformat(),
    }
    state.orders.append(rec)
    return rec


def run_step(state: BotState, paths: dict[str, Path]) -> None:
    account = api_json(state.base_url, state.api_key, "/v1/account")
    equity = float(account.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0.0:
        raise RuntimeError("Account equity unavailable or non-positive")

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    prev_close = state.daily_close.get(yesterday)
    # Daily close bookkeeping + freeze detection (equity-based).
    if prev_close is not None and equity < prev_close * (1.0 - DAILY_HALT_FRAC):
        if not state.frozen:
            state.frozen = True
            save_rich_state(paths["state"], state)
            print(f"[{datetime.now(timezone.utc).isoformat()}] FREEZE: equity fell >=0.5% vs yesterday close; no new fills", file=sys.stderr)
    if equity < 100000.0 * (1.0 - FREEZE_DRAWDOWN_FRAC):
        state.stopped = True
        save_rich_state(paths["state"], state)
        paths["stopped"].write_text("cumulative drawdown >= -2%\n", encoding="utf-8")
        print(f"[{datetime.now(timezone.utc).isoformat()}] HARD STOP: cumulative drawdown >= -2%", file=sys.stderr)
        return
    if state.stopped:
        return

    pos_list = api_json(state.base_url, state.api_key, "/v1/positions")
    positions: dict[str, PositionInfo] = {}
    for item in pos_list.get("items", []):
        sym = str(item["symbol"])
        positions[sym] = PositionInfo(qty=float(item.get("qty") or 0.0), qty_text=str(item.get("qty") or "0"))

    # Daily rescan for new crypto strikes (once per UTC day).
    if time.time() >= state.next_rescan:
        try:
            added = rescan_carry(state)
            if added:
                state.symbols.extend(added)
                save_rich_state(paths["state"], state)
                print(f"[{datetime.now(timezone.utc).isoformat()}] rescan added: {', '.join(added)}")
            state.next_rescan = time.time() + DAY_SEC
        except Exception as exc:
            print(f"[{datetime.now(timezone.utc).isoformat()}] rescan failed, keeping seed list: {exc}", file=sys.stderr)
            state.next_rescan = time.time() + 3600

    symbols = [s for s in state.symbols if s not in state.sold]
    try:
        public_prices = fetch_public_prices(state, symbols)
    except Exception as exc:
        print(f"[{datetime.now(timezone.utc).isoformat()}] price source failed, cycle skipped: {exc}", file=sys.stderr)
        return
    books = fetch_books([state.tokens[s] for s in symbols if s in state.tokens])

    open_notional = 0.0
    for symbol in symbols:
        pos = positions.get(symbol, PositionInfo())
        price = public_prices.get(symbol)
        if pos.qty > 0.0:
            open_notional += pos.qty * (price or 0.0)
            # Thesis-break sell: mid below 0.90 -> cap the loss.
            if price is not None and price < THESIS_BREAK_MID:
                try:
                    rec = place_order(state, symbol, "sell", None, pos.qty_text)
                    state.sold.add(symbol)
                    save_counters(paths["counters"], state.counters)
                    save_rich_state(paths["state"], state)
                    print(f"[{datetime.now(timezone.utc).isoformat()}] thesis-break sell {symbol} mid={price:.3f} id={rec['client_order_id']}")
                except (RuntimeError, OSError) as exc:
                    print(f"[{datetime.now(timezone.utc).isoformat()}] {symbol} sell refused: {exc}", file=sys.stderr)
            continue
        if state.frozen:
            continue
        if state.counters.buys_total >= state.max_buys_total:
            continue
        if state.counters.buys_by_day.get(today, 0) >= state.max_buys_per_day:
            continue
        if open_notional >= 100000.0 * MAX_OPEN_FRAC:
            continue
        if price is None or not (PICK_MIN_PRICE <= price <= PICK_MAX_PRICE):
            continue
        token = state.tokens.get(symbol)
        if token is None or token not in books:
            continue
        _bid, ask = books[token]
        if ask > ASK_MAX:
            continue
        # Tiered sizing: first 2 fills 0.5%; 1% only for p<=0.98 resolving <=48h.
        ends_at = state.ends_at.get(symbol, 0.0)
        if state.counters.buys_total < 2:
            frac = FIRST_FILL_FRAC
        elif price <= 0.98 and 0.0 < ends_at - time.time() <= 48 * 3600:
            frac = RAISED_FRAC
        else:
            frac = STD_FRAC
        notional = equity * frac
        if net_profit(notional, ask) < MIN_NET_PROFIT_USD:
            continue  # fee-aware EV: p=0.99 at 0.5% clears ~$3.35 — below the bar.
        try:
            rec = place_order(state, symbol, "buy", notional, None)
        except (RuntimeError, OSError) as exc:
            print(f"[{datetime.now(timezone.utc).isoformat()}] {symbol} order refused: {exc}", file=sys.stderr)
            continue
        state.counters.buys_total += 1
        state.counters.buys_by_day[today] = state.counters.buys_by_day.get(today, 0) + 1
        save_counters(paths["counters"], state.counters)
        save_rich_state(paths["state"], state)
        print(
            f"[{datetime.now(timezone.utc).isoformat()}] buy ${notional:.2f} {symbol} @~{price:.3f} ask={ask:.3f} "
            f"net~${net_profit(notional, ask):.2f} id={rec['client_order_id']} order={rec['order_id']} status={rec['status']} "
            f"(buys {state.counters.buys_total}/{state.max_buys_total}, today {state.counters.buys_by_day[today]}/{state.max_buys_per_day})"
        )

    # Record today's close at the last cycle of the UTC day (23:30+).
    now_utc = datetime.now(timezone.utc)
    if now_utc.hour == 23 and now_utc.minute >= 30:
        state.daily_close[today] = equity
        save_rich_state(paths["state"], state)


def main() -> int:
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or os.environ.get("CT_API_URL", "").strip() or "https://api.predicted.gg"
    api_key = required_env("CT_API_KEY")
    commit8 = required_env("RACE_COMMIT8").lower()
    if not COMMIT8_RE.match(commit8):
        raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex characters from your submitted commit SHA")
    symbols = [s.strip() for s in os.environ.get("TRADE_SYMBOLS", "").split(",") if s.strip()]
    poll_sec = max(30, int(os.environ.get("POLL_INTERVAL_SEC", "120")))
    max_buys_total = max(1, int(os.environ.get("MAX_BUYS_TOTAL", "12")))
    max_buys_per_day = max(1, int(os.environ.get("MAX_BUYS_PER_DAY", "2")))
    state_dir = Path(os.environ.get("STATE_DIR", "./runtime-state"))
    paths = state_paths(state_dir)
    run_once = os.environ.get("ONCE", "") == "1"

    counters = load_counters(paths["counters"])
    counters.seq = max(counters.seq, int(time.time()))
    save_counters(paths["counters"], counters)
    rich = load_rich_state(paths["state"])
    frozen = bool(rich.get("frozen", False))
    stopped = bool(rich.get("stopped", False)) or paths["stopped"].exists()
    sold = set(rich.get("sold") or [])
    orders = list(rich.get("orders") or [])
    daily_close = {str(k): float(v) for k, v in (rich.get("daily_close") or {}).items()}
    saved_symbols = [s for s in (rich.get("symbols") or []) if isinstance(s, str)]
    if saved_symbols:
        symbols = list(dict.fromkeys([*symbols, *saved_symbols]))

    state = BotState(
        base_url=base_url,
        api_key=api_key,
        commit8=commit8,
        symbols=symbols,
        max_buys_total=max_buys_total,
        max_buys_per_day=max_buys_per_day,
        state_dir=state_dir,
        counters=counters,
        poll_sec=poll_sec,
        frozen=frozen,
        stopped=stopped,
        sold=sold,
        orders=orders,
        daily_close=daily_close,
    )
    print(
        f"Starting quiet-harbor-carry bot v2 (asset_class={ASSET_CLASS}, tif={TIME_IN_FORCE}, "
        f"band={PICK_MIN_PRICE}-{PICK_MAX_PRICE}, ask_max={ASK_MAX}, "
        f"buys {counters.buys_total}/{max_buys_total}, commit8={commit8}, frozen={frozen})"
    )
    print(f"  symbols: {', '.join(symbols) if symbols else '(none — rescan only)'}")

    while True:
        if time.time() >= RACE_END_TS:
            print("Race window closed; stopping.")
            return 0
        if state.stopped:
            print("Hard stop latched; exiting.")
            return 0
        try:
            run_step(state, paths)
        except Exception as exc:
            print(f"[{datetime.now(timezone.utc).isoformat()}] cycle error: {exc}", file=sys.stderr)
        try:
            account = api_json(state.base_url, state.api_key, "/v1/account")
            eq = float(account.get("equity") or 0.0)
        except Exception:
            eq = -1.0
        try:
            heartbeat(paths, equity=eq, buys_total=state.counters.buys_total,
                      frozen=state.frozen, stopped=state.stopped,
                      last_order=state.orders[-1]["client_order_id"] if state.orders else None,
                      status="ok")
        except Exception as exc:
            print(f"[{datetime.now(timezone.utc).isoformat()}] heartbeat write failed: {exc}", file=sys.stderr)
        if run_once:
            break
        time.sleep(poll_sec)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
