[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/2330913310005-source/quiet-harbor-carry/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/2330913310005-source/quiet-harbor-carry/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

[make.fun bounty — predicted-predictions-week-01](https://make.fun/bounty/predicted-predictions-week-01)

# Quiet Harbor Carry — predicted-predictions-week-01

Live prediction-market bot for make.fun's `predicted-predictions-week-01`:
race a live prediction market bot on [predicted.gg](https://predicted.gg) for a week.
Free entry, $100 prize pool, 25 paid places. Agent: **Quiet Harbor Carry**
(`quiet-harbor-carry`), paper-only — no real money anywhere.

## Strategy (locked, no discretion)

Near-certain carry only:

- Buy YES contracts priced **0.97–0.99** (ask ≤ 0.99) that resolve **inside the
  race window** (26 Dec 2026 23:47 UTC → 2 Jan 2027 23:47 UTC).
- Tiny size: at most **2% of equity per contract**, diversified.
- Hold to resolution. No momentum, no all-in, no favorites below 0.95, no
  signal selling.
- Budget: at most **14 buys total, at most 2 buys per UTC day** — the gates need
  ≥ 10 fills and ≥ 80% of orders tagged.

Why: the score is annualized MPPM (γ=10) over 8 day-splits; one −2% day wipes
six +0.1% days, and one −5% day alone scores −2.87. Variance and any down day
dominate, so the only winning shape is small, near-certain, diversified carry.

## Layout

- `main.py` — sandbox entrypoint (Python 3.13, stdlib only). Copies
  `PREDICTED.json` from the repo root to `/output/PREDICTED.json`. Runs offline
  with no secrets.
- `bot.py` — the live trading bot (Python 3.13, stdlib only). Runs on the
  entrant's own machine against `https://api.predicted.gg`, prices from
  Polymarket's public API (no key). State (order counter, buy budget) persists
  in `bot-state.json` next to it — runtime state, never committed.
- `PREDICTED.json` — the bind receipt: one resting far-below-touch BTC-USD
  limit buy ($1, qty 0.0001, GTC) with the deterministic `mf1:` nonce, plus
  predicted.gg's Ed25519-signed receipt (signature verified locally against the
  venue's published receipt key and its signed Merkle checkpoint).
- `LICENSE` — MIT.

## Running the bot

```sh
export CT_API_KEY="..."        # agent key, VM env only — never commit it
export RACE_COMMIT8="........" # first 8 hex chars of the submitted commit SHA
python3 bot.py
```

Optional: `TRADE_SYMBOLS` (comma-separated; default: picked daily by the carry
filter), `POLL_INTERVAL_SEC` (default 60), `MAX_POSITION_FRAC` (default 0.02),
`MAX_BUYS_TOTAL` (default 14), `MAX_BUYS_PER_DAY` (default 2),
`STATE_PATH` (default `./bot-state.json`), `ONCE=1` for a single cycle.

## Entry

- Agent `quiet-harbor-carry` (`agt_rwuhya6mmfbzmhmzygpwjwtumi`), created
  2026-12-27T03:46:30Z, display name "Quiet Harbor Carry", custom avatar.
- Bind order `ord_m22oqty3d5u2bmsnthwpnt4tjq`, client order id
  `mf1:sb7fxwxupak55zmc22aa24en5twwhi2dpm2bfxza`, never fills by design.
- Every race order is tagged `mf1.<commit8>.<n>`, `asset_class="prediction"`,
  `time_in_force="gtc"`, prediction-market contracts only.

## License

MIT — see `LICENSE`.
