# Why Did It Move?

**A Solana token move-explainer agent.** Enter a Solana token, or pick one of today's biggest Solana movers. The agent runs a visible, step-by-step research plan over the CoinGecko API and the Solana chain. Then it ranks the **likely drivers** of the move by evidence. Every number in the note links to the exact step, endpoint and UTC timestamp it came from.

Built for the **Long Tail** hackathon (Superteam × CoinGecko), **AI Agents with CoinGecko Data** track.
Built from **14 Dec 2026**, during the hackathon window.

- Live: https://why-did-it-move.vercel.app
- Demo video: _link to be added_

> Likely drivers, not certainty. No price predictions. Not financial advice. Data by CoinGecko API.

![Agent trace](docs/screenshots/01-agent-trace.png)

## What the agent does

1. **Resolve.** It accepts a mint, a ticker or a preset (JUP, BONK, WIF). Tickers are matched in this order: today's movers list, then CoinGecko `/search` → coin → Solana platform mint, then the highest-volume Solana pool from onchain search.
2. **Token snapshot.** Price, FDV, liquidity across pools, 24h DEX volume and the CoinGecko coin id.
3. **Pools and price action.** 1h, 6h and 24h price change on the main pool (most 24h volume), buy and sell counts across pools, pools created in the last 72h, and pools that report more reserve than the token's total liquidity.
4. **Hourly candles.** Up to 168 hourly OHLCV candles for the main pool. It finds **when the move started** (the 24h low or high before the run), the biggest single hour, and the last 24h volume against a normal day (the median of the prior days).
5. **Recent trades.** The last 300 trades: buy vs sell volume, the largest trades, the top wallet's share of the move-side flow, and wallets that both bought and sold.
6. **Category and narrative.** CoinGecko coin categories (24h market-cap change of the most specific category) and the token's onchain narrative (median 24h change of other Solana pools in that GeckoTerminal category), plus holder distribution.
7. **Market backdrop.** SOL's 24h change.
8. **Solana RPC cross-check.** `getAccountInfo` (jsonParsed) and `getTokenSupply` straight from a public Solana RPC: onchain supply vs CoinGecko's supply, mint and freeze authority vs CoinGecko's flags, and the token program (SPL Token or Token-2022).

The **rule engine** then scores each candidate driver and ranks them:

| Driver | Fires when (summary) |
|---|---|
| Category-wide move | the token's category or narrative moved 2%+ the same way |
| Market-wide move | SOL moved 3%+ the same way |
| Volume spike / on thin liquidity | 24h main-pool volume is 2x+ a normal day (thin: under $250K liquidity and 3x+ turnover) |
| Buy / sell pressure | 1.25x+ more buys than sells (or the reverse) across pools |
| Single large buyer / seller | one wallet is 25%+ of the move-side flow and $5K+ in the last 300 trades |
| Same-wallet round trips | one wallet both bought and sold $5K+ (bot, arb or wash) |
| New pool listed | pools created in 72h carry 15%+ of volume, or one holds $50K+ |
| Sudden one-hour jump / drop | one hour is 30%+ of the 24h move (log terms) |
| Thin liquidity | under $100K liquidity across all pools |

If nothing fires strongly, it says **"No clear driver found"**, and it lists what it checked and ruled out.

### Agent design: rule-based, no LLM

No LLM API key was available for this project, so the agent is **deterministic**: planner → tools → rule engine → templated note. Because of that, every number in the note is copied from a tool result, and nothing can be made up. The trace, the thresholds and the scores are all visible.

## How CoinGecko API is used

All market data comes from the CoinGecko Pro API (`https://pro-api.coingecko.com/api/v3`), called server-side with the key kept on the server:

| Endpoint | Used for |
|---|---|
| `/onchain/networks/solana/trending_pools?duration=24h&include=base_token` | today's Solana movers list |
| `/search`, `/coins/{id}` | ticker → coin → Solana mint; coin categories |
| `/onchain/search/pools?network=solana` | fallback ticker resolution |
| `/onchain/networks/solana/tokens/{mint}` | price, FDV, total liquidity, 24h volume, coin id |
| `/onchain/networks/solana/tokens/{mint}/pools` | per-pool price change, volume, buys/sells, reserve, pool age |
| `/onchain/networks/solana/pools/{pool}/ohlcv/hour` | when the move started, biggest hour, volume vs normal |
| `/onchain/networks/solana/tokens/{mint}/trades` | large trades, top wallets, round trips |
| `/onchain/networks/solana/tokens/{mint}/info` | GeckoTerminal categories, holders, mint/freeze flags |
| `/coins/categories` | 24h market-cap change of the token's categories |
| `/onchain/categories/{id}/pools` | onchain narrative move |
| `/simple/price?ids=solana` | market backdrop |

AI Coin Insights (`/coins/{id}/insights`) returned 401 on this plan, so the agent doesn't use it. Responses are cached in memory for 5 minutes (trades and SOL price for 2).

## How Solana is used

- It's Solana-only: every token, pool, trade and narrative comes from Solana onchain data.
- The agent reads the chain itself through a public Solana RPC. It calls `getAccountInfo` (jsonParsed) on the mint and `getTokenSupply`, then checks the onchain supply and mint/freeze authority against what CoinGecko reports. A live mint or freeze authority becomes a risk flag.

## Setup

```bash
git clone https://github.com/flokiweb3/why-did-it-move && cd why-did-it-move
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # paste your CoinGecko Pro API key
uvicorn app.main:app --port 8811
# open http://127.0.0.1:8811
```

Deploy: import the repo in Vercel (FastAPI preset is detected from `pyproject.toml`), add `COINGECKO_API_KEY` as an environment variable, deploy. Optional: `SOLANA_RPC_URLS` (comma-separated).

## API

| Route | What it returns |
|---|---|
| `GET /api/run?q=<mint or ticker>` | NDJSON stream: one event per agent step, then the note |
| `GET /api/movers` | today's Solana movers |
| `GET /api/presets` | JUP, BONK, WIF |
| `GET /api/health` | status and whether the key is configured (never the key) |

## Screenshots

| | |
|---|---|
| ![Trace](docs/screenshots/01-agent-trace.png) | ![Note](docs/screenshots/02-note-with-citations.png) |
| ![Risky token](docs/screenshots/03-risky-token-flags.png) | |

---
Data by CoinGecko API. Not financial advice.
