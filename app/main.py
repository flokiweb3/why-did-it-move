"""Why Did It Move? - a Solana token move-explainer agent.

The agent runs a fixed research plan of tool calls against the CoinGecko Pro API and a
public Solana RPC, streams every step to the browser as a live trace, then a rule engine
ranks the likely drivers of the move. Every number in the note cites the step (endpoint +
UTC timestamp) it came from. No LLM is used: planner -> tools -> rules -> templated note.

The CoinGecko key is read from the environment, used server-side only, and never sent to
the browser, logged or returned.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
API = "https://pro-api.coingecko.com/api/v3"
TTL = int(os.environ.get("WHY_TTL", "300"))
RPCS = [u for u in os.environ.get("SOLANA_RPC_URLS", "https://api.mainnet-beta.solana.com,https://solana-mainnet.gateway.tatum.io").split(",") if u]
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
PRESETS = [
    {"symbol": "JUP", "name": "Jupiter", "mint": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"},
    {"symbol": "BONK", "name": "Bonk", "mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"},
    {"symbol": "WIF", "name": "dogwifhat", "mint": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm"},
]
SKIP_MOVERS = {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
               "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
GENERIC_CAT = re.compile(r"ecosystem|index|portfolio|made in|holdings|alleged|binance|coinbase|world liberty|top 100", re.I)


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


_load_dotenv()
KEY = os.environ.get("COINGECKO_API_KEY", "").strip()

app = FastAPI(title="Why Did It Move?", docs_url=None, redoc_url=None)
_cache: dict[str, dict] = {}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fnum(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def usd(x) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    if a >= 1e9: return f"${x/1e9:.2f}B"
    if a >= 1e6: return f"${x/1e6:.2f}M"
    if a >= 1e3: return f"${x/1e3:.1f}K"
    if a >= 1: return f"${x:,.2f}"
    if a == 0: return "$0"
    d = max(2, -int(f"{a:e}".split("e")[1]) + 3)
    return f"${x:.{d}f}"


def pct(x, d=1) -> str:
    return "n/a" if x is None else f"{x:+.{d}f}%"


def cached(key: str, ttl: int):
    hit = _cache.get(key)
    if hit and time.time() - hit["t"] < ttl:
        return hit["v"]
    return None


def put(key: str, v):
    _cache[key] = {"t": time.time(), "v": v}
    return v


async def cg(c: httpx.AsyncClient, path: str, params: dict | None = None, ttl: int = TTL):
    """GET a CoinGecko Pro endpoint. Returns (json, fetched_at_iso, display_endpoint)."""
    shown = path + ("?" + "&".join(f"{k}={v}" for k, v in params.items()) if params else "")
    ck = "cg:" + shown
    hit = cached(ck, ttl)
    if hit:
        return hit
    last = None
    for attempt in range(3):
        r = await c.get(API + path, params=params, headers={"x-cg-pro-api-key": KEY, "accept": "application/json"})
        if r.status_code == 429:
            await asyncio.sleep(1.2 * (attempt + 1)); continue
        last = r.status_code
        if r.status_code >= 400:
            return ({"_status": r.status_code}, now_iso(), shown)
        return put(ck, (r.json(), now_iso(), shown))
    return ({"_status": last or 429}, now_iso(), shown)


async def rpc(c: httpx.AsyncClient, method: str, params: list):
    errs = []
    for url in RPCS:
        for attempt in range(2):
            try:
                r = await c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=12)
                j = r.json()
                if "result" in j:
                    return j["result"], now_iso(), url.split("//")[-1].split("/")[0]
                errs.append(str(j.get("error", {}).get("code")))
            except Exception as e:  # noqa: BLE001
                errs.append(type(e).__name__)
            await asyncio.sleep(0.6)
    return None, now_iso(), "rpc failed (" + ",".join(errs[-2:]) + ")"


def rel_id(item: dict, k: str) -> str:
    return (((item.get("relationships") or {}).get(k) or {}).get("data") or {}).get("id", "")


class Run:
    """Collects steps; each step has a number used for citations."""

    def __init__(self):
        self.steps: list[dict] = []

    def step(self, title: str, tool: str, endpoint: str, at: str, ok: bool, lines: list[str], ms: int, data: dict | None = None) -> dict:
        s = {"type": "step", "n": len(self.steps) + 1, "title": title, "tool": tool, "endpoint": endpoint, "at": at,
             "ok": ok, "lines": lines, "ms": ms, "data": data or {}}
        self.steps.append(s)
        return s


async def resolve(c: httpx.AsyncClient, q: str):
    q = q.strip()
    if MINT_RE.match(q):
        return q, None
    sym = q.upper().lstrip("$")
    for p in PRESETS:
        if p["symbol"] == sym:
            return p["mint"], ("preset", f"{sym} is a preset: {p['mint']}")
    mv = cached("movers", TTL * 4)
    for m in (mv or {}).get("movers", []):
        if m["symbol"].upper() == sym:
            return m["mint"], ("search", "/onchain/networks/solana/trending_pools (today's movers list)", mv["at"], f"matched today's movers list")
    sj, at, ep = await cg(c, "/search", {"query": sym})
    for coin in (sj.get("coins") or [])[:6]:
        if (coin.get("symbol") or "").upper() == sym:
            cd, at2, ep2 = await cg(c, f"/coins/{coin['id']}", {"localization": "false", "tickers": "false", "community_data": "false", "developer_data": "false", "sparkline": "false"})
            m = ((cd.get("platforms") or {}).get("solana") or "").strip()
            if m:
                return m, ("search", ep + " + " + ep2, at2, f"CoinGecko coin '{coin['id']}' (rank {coin.get('market_cap_rank') or 'n/a'}) lists this Solana mint")
    j, at, ep = await cg(c, "/onchain/search/pools", {"query": sym, "network": "solana"})
    best, best_v = None, -1.0
    for it in j.get("data", []) or []:
        a = it.get("attributes", {})
        base = (a.get("name") or "").split("/")[0].strip().upper().lstrip("$")
        v = fnum((a.get("volume_usd") or {}).get("h24")) or 0
        if base == sym and v > best_v:
            best, best_v = rel_id(it, "base_token").replace("solana_", ""), v
    return best, ("search", ep, at, f"highest 24h-volume Solana pool with that base symbol ({usd(best_v)} volume)")


async def agent(q: str):
    t_all = time.time()
    run = Run()
    async with httpx.AsyncClient(timeout=25) as c:
        # 1. resolve ---------------------------------------------------------------
        t0 = time.time()
        mint, how = await resolve(c, q)
        if not mint:
            yield run.step("Resolve token", "onchain search", how[1] if how else "-", how[2] if how else now_iso(), False,
                           [f"No Solana pool found for '{q}'. Try a mint address."], int((time.time() - t0) * 1000))
            yield {"type": "error", "message": f"Could not resolve '{q}' to a Solana token."}
            return
        if how and how[0] == "search":
            yield run.step("Resolve ticker", "onchain search", how[1], how[2], True,
                           [f"'{q}' -> mint {mint}", f"Why: {how[3]}"],
                           int((time.time() - t0) * 1000))

        # 2. token snapshot ----------------------------------------------------------
        t0 = time.time()
        tok, at, ep = await cg(c, f"/onchain/networks/solana/tokens/{mint}")
        ta = (tok.get("data") or {}).get("attributes") or {}
        if not ta:
            yield run.step("Token snapshot", "onchain token", ep, at, False, [f"CoinGecko has no Solana token data for {mint} (HTTP {tok.get('_status')})."], int((time.time() - t0) * 1000))
            yield {"type": "error", "message": "No onchain data for this mint."}
            return
        sym = ta.get("symbol") or "?"
        price, fdv = fnum(ta.get("price_usd")), fnum(ta.get("fdv_usd"))
        reserve_all, vol24_all = fnum(ta.get("total_reserve_in_usd")), fnum((ta.get("volume_usd") or {}).get("h24"))
        coin_id = ta.get("coingecko_coin_id")
        S_tok = run.step("Token snapshot", "onchain token", ep, at, True, [
            f"{ta.get('name')} ({sym}) price {usd(price)}, FDV {usd(fdv)}",
            f"Liquidity across pools {usd(reserve_all)} · 24h DEX volume {usd(vol24_all)}",
            f"CoinGecko coin id: {coin_id or 'none (onchain-only token)'}",
        ], int((time.time() - t0) * 1000), {"symbol": sym, "name": ta.get("name"), "mint": mint, "image": ta.get("image_url")})
        yield {"type": "token", "symbol": sym, "name": ta.get("name"), "mint": mint, "image": ta.get("image_url")}
        yield S_tok

        # 3. pools ------------------------------------------------------------------------
        t0 = time.time()
        pj, at, ep = await cg(c, f"/onchain/networks/solana/tokens/{mint}/pools", {"sort": "h24_volume_usd_desc"})
        pools = []
        for it in pj.get("data", []) or []:
            a = it.get("attributes", {})
            if not rel_id(it, "base_token").endswith(mint):
                continue
            tx, vol, pc = a.get("transactions") or {}, a.get("volume_usd") or {}, a.get("price_change_percentage") or {}
            created = a.get("pool_created_at")
            age_h = None
            if created:
                try:
                    age_h = (time.time() - datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp()) / 3600
                except ValueError:
                    pass
            pools.append({"addr": a.get("address"), "name": a.get("name"), "dex": rel_id(it, "dex"),
                          "reserve": fnum(a.get("reserve_in_usd")) or 0, "v24": fnum(vol.get("h24")) or 0,
                          "h1": fnum(pc.get("h1")), "h6": fnum(pc.get("h6")), "h24": fnum(pc.get("h24")),
                          "b24": (tx.get("h24") or {}).get("buys") or 0, "s24": (tx.get("h24") or {}).get("sells") or 0,
                          "age_h": age_h, "created": created})
        if not pools:
            yield run.step("Pools & price action", "onchain pools", ep, at, False, ["No pools where this token is the base token."], int((time.time() - t0) * 1000))
            yield {"type": "error", "message": "No tradable pools found."}
            return
        main_pool = max(pools, key=lambda p: (p["v24"], p["reserve"]))
        fake_res = [p for p in pools if reserve_all and p["reserve"] > 1.2 * reserve_all]
        b24, s24 = sum(p["b24"] for p in pools), sum(p["s24"] for p in pools)
        v24_pools = sum(p["v24"] for p in pools)
        new_pools = [p for p in pools if p["age_h"] is not None and p["age_h"] <= 72]
        new_share = (sum(p["v24"] for p in new_pools) / v24_pools * 100) if v24_pools else 0
        move = main_pool["h24"]
        S_pools = run.step("Pools & price action", "onchain pools", ep, at, True, [
            f"Main pool {main_pool['name']} on {main_pool['dex']} ({usd(main_pool['reserve'])} reserve)",
            f"Price change 1h {pct(main_pool['h1'])} · 6h {pct(main_pool['h6'])} · 24h {pct(move)}",
            f"24h trades across {len(pools)} pools: {b24:,} buys vs {s24:,} sells",
            f"Pools created in the last 72h: {len(new_pools)} ({new_share:.1f}% of 24h pool volume)",
        ] + ([f"{len(fake_res)} pool(s) report more reserve than the token's whole liquidity ({usd(reserve_all)}), e.g. {fake_res[0]['name']} at {usd(fake_res[0]['reserve'])}: treat as unreliable"] if fake_res else []), int((time.time() - t0) * 1000))
        yield S_pools

        # 4. OHLCV -----------------------------------------------------------------------
        t0 = time.time()
        oj, at, ep = await cg(c, f"/onchain/networks/solana/pools/{main_pool['addr']}/ohlcv/hour",
                              {"aggregate": 1, "limit": 168, "currency": "usd", "token": mint})
        rows = sorted(((oj.get("data") or {}).get("attributes") or {}).get("ohlcv_list") or [])
        ohlcv = {}
        hh = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%b %d %H:00 UTC")
        if len(rows) >= 30:
            last = rows[-1][0]
            win = [r for r in rows if r[0] > last - 24 * 3600]
            vol24h = sum(r[5] for r in win)
            days = []
            for d in range(1, 7):
                chunk = [r for r in rows if last - (d + 1) * 24 * 3600 < r[0] <= last - d * 24 * 3600]
                if len(chunk) >= 12:
                    days.append(sum(r[5] for r in chunk) * 24 / len(chunk))
            normal = statistics.median(days) if days else None
            ratio = vol24h / normal if normal else None
            o24 = win[0][1]
            c_now = win[-1][4]
            chg = (c_now / o24 - 1) * 100 if o24 else None
            up = (move if move is not None else (chg or 0)) >= 0
            ext = min(win, key=lambda r: r[4]) if up else max(win, key=lambda r: r[4])
            idx = win.index(ext)
            start_ts = win[idx + 1][0] if idx < len(win) - 1 else ext[0]
            big = max(win, key=lambda r: abs(r[4] / r[1] - 1) if r[1] else 0)
            big_pct = (big[4] / big[1] - 1) * 100 if big[1] else 0
            ohlcv = {"chg": chg, "vol24": vol24h, "normal": normal, "ratio": ratio, "start": start_ts, "ext_close": ext[4],
                     "big_ts": big[0], "big_pct": big_pct, "days": len(days)}
            S_ohlcv = run.step("Hourly candles: when did it start?", "pool OHLCV", ep, at, True, [
                f"Last 24 hourly candles: {pct(chg)} ({usd(o24)} -> {usd(c_now)})",
                f"Move started around {hh(start_ts)} (24h {'low' if up else 'high'} close {usd(ext[4])})",
                f"Biggest single hour: {pct(big_pct)} at {hh(big[0])}",
                f"Main-pool volume last 24h {usd(vol24h)} vs normal day {usd(normal)} (median of prior {len(days)} days) = {ratio:.1f}x" if ratio else "Not enough history for a normal-volume baseline",
            ], int((time.time() - t0) * 1000), {"series": [[r[0], r[4], r[5]] for r in rows[-72:]], "start": start_ts})
        else:
            S_ohlcv = run.step("Hourly candles: when did it start?", "pool OHLCV", ep, at, False,
                               [f"Only {len(rows)} hourly candles returned; skipping timing and volume baseline."], int((time.time() - t0) * 1000))
        yield S_ohlcv

        # 5. trades -----------------------------------------------------------------------
        t0 = time.time()
        tj, at, ep = await cg(c, f"/onchain/networks/solana/tokens/{mint}/trades", ttl=120)
        trades = []
        for it in tj.get("data", []) or []:
            a = it.get("attributes", {})
            trades.append({"kind": a.get("kind"), "v": fnum(a.get("volume_in_usd")) or 0, "w": a.get("tx_from_address"), "ts": a.get("block_timestamp")})
        tr = {}
        if trades:
            bv = sum(t["v"] for t in trades if t["kind"] == "buy")
            sv = sum(t["v"] for t in trades if t["kind"] == "sell")
            side = "buy" if (move or 0) >= 0 else "sell"
            per: dict[str, float] = {}
            for t in trades:
                if t["kind"] == side:
                    per[t["w"]] = per.get(t["w"], 0) + t["v"]
            side_v = bv if side == "buy" else sv
            top_w, top_v = (max(per.items(), key=lambda kv: kv[1]) if per else (None, 0))
            share = top_v / side_v * 100 if side_v else 0
            ts_sorted = sorted(t["ts"] for t in trades if t["ts"])
            largest = sorted(trades, key=lambda t: -t["v"])[:3]
            per_o: dict[str, float] = {}
            for t in trades:
                if t["kind"] != side:
                    per_o[t["w"]] = per_o.get(t["w"], 0) + t["v"]
            top_o = max(per_o.items(), key=lambda kv: kv[1]) if per_o else (None, 0)
            wash = bool(top_w and top_w == top_o[0] and min(top_v, top_o[1]) >= 5000)
            tr = {"wash": wash, "wash_v": min(top_v, top_o[1]) if wash else 0, "n": len(trades), "bv": bv, "sv": sv, "side": side, "top_w": top_w, "top_v": top_v, "share": share, "wallets": len(per)}
            short = lambda w: (w[:4] + "…" + w[-4:]) if w else "?"
            span = f"{ts_sorted[0][5:16].replace('T', ' ')} to {ts_sorted[-1][5:16].replace('T', ' ')} UTC" if ts_sorted else ""
            S_tr = run.step("Recent trades & big wallets", "onchain trades", ep, at, True, [
                f"Last {len(trades)} trades ({span}): buys {usd(bv)} vs sells {usd(sv)}",
                f"Top {side}er {short(top_w)}: {usd(top_v)} = {share:.1f}% of {side} volume in the sample ({len(per)} wallets {side}ing)",
                "Largest trades: " + ", ".join(f"{t['kind']} {usd(t['v'])}" for t in largest),
            ], int((time.time() - t0) * 1000))
        else:
            S_tr = run.step("Recent trades & big wallets", "onchain trades", ep, at, False, ["No recent trades returned."], int((time.time() - t0) * 1000))
        yield S_tr

        # 6. narrative ---------------------------------------------------------------------
        t0 = time.time()
        info, at_i, ep_i = await cg(c, f"/onchain/networks/solana/tokens/{mint}/info")
        ia = (info.get("data") or {}).get("attributes") or {}
        cat = None
        lines = []
        eps_used = [ep_i]
        at_n = at_i
        if coin_id:
            cd, at_c, ep_c = await cg(c, f"/coins/{coin_id}", {"localization": "false", "tickers": "false", "community_data": "false", "developer_data": "false", "sparkline": "false"})
            cl, at_l, ep_l = await cg(c, "/coins/categories", ttl=600)
            eps_used += [ep_c, ep_l]; at_n = at_l
            names = [n for n in (cd.get("categories") or []) if n and not GENERIC_CAT.search(n)]
            by = {x.get("name"): x for x in (cl if isinstance(cl, list) else [])}
            matched = [by[n] for n in names if n in by and fnum(by[n].get("market_cap_change_24h")) is not None and (fnum(by[n].get("market_cap")) or 0) >= 5e7]
            matched.sort(key=lambda x: fnum(x.get("market_cap")) or 0)
            if matched:
                m0 = matched[0]
                cat = {"name": m0["name"], "chg": fnum(m0["market_cap_change_24h"]), "kind": "coin category"}
                lines.append("Categories (24h market cap): " + " · ".join(f"{m['name']} {pct(fnum(m['market_cap_change_24h']))}" for m in matched[:3]))
        gids = ia.get("gt_category_ids") or []
        if gids:
            oc, at_o, ep_o = await cg(c, f"/onchain/categories/{gids[0]}/pools", {"sort": "h24_volume_usd_desc"})
            eps_used.append(ep_o)
            ch = [fnum((it.get("attributes", {}).get("price_change_percentage") or {}).get("h24")) for it in oc.get("data", []) or []
                  if str(it.get("id", "")).startswith("solana_") and not rel_id(it, "base_token").endswith(mint)]
            ch = [x for x in ch if x is not None]
            nm = (ia.get("categories") or [gids[0]])[0]
            if len(ch) >= 3:
                med = statistics.median(ch)
                lines.append(f"Onchain narrative '{nm}': median 24h {pct(med)} across {len(ch)} other Solana pools")
                if cat is None:
                    cat = {"name": nm, "chg": med, "kind": "onchain narrative"}
        hold = (ia.get("holders") or {}).get("distribution_percentage") or {}
        if hold.get("top_10"):
            lines.append(f"Top 10 holders own {fnum(hold['top_10']):.1f}% · {((ia.get('holders') or {}).get('count') or 0):,} holders")
        if not lines:
            lines.append("No category or narrative data for this token.")
        S_cat = run.step("Category & narrative", "categories", " + ".join(eps_used), at_n, cat is not None, lines, int((time.time() - t0) * 1000))
        yield S_cat

        # 7. market --------------------------------------------------------------------------
        t0 = time.time()
        sp, at, ep = await cg(c, "/simple/price", {"ids": "solana", "vs_currencies": "usd", "include_24hr_change": "true"}, ttl=120)
        sol = fnum((sp.get("solana") or {}).get("usd_24h_change"))
        S_mkt = run.step("Market backdrop (SOL)", "simple price", ep, at, sol is not None,
                         [f"SOL 24h {pct(sol)} at {usd(fnum((sp.get('solana') or {}).get('usd')))}"], int((time.time() - t0) * 1000))
        yield S_mkt

        # 8. Solana RPC cross-check ----------------------------------------------------------
        t0 = time.time()
        (acc, at_a, host_a), (big, at_b, host_b) = await asyncio.gather(
            rpc(c, "getAccountInfo", [mint, {"encoding": "jsonParsed"}]), rpc(c, "getTokenSupply", [mint]))
        lines, ok = [], False
        rpc_d = {}
        pinfo = ((((acc or {}).get("value") or {}).get("data") or {}).get("parsed") or {}).get("info") if acc else None
        if pinfo:
            ok = True
            dec = int(pinfo.get("decimals") or 0)
            supply = int(pinfo.get("supply") or 0) / 10 ** dec
            cg_sup = fnum(ta.get("normalized_total_supply"))
            diff = abs(supply - cg_sup) / cg_sup * 100 if cg_sup else None
            ma, fa = pinfo.get("mintAuthority"), pinfo.get("freezeAuthority")
            agree = "match" if diff is not None and diff < 0.5 else (f"{diff:.2f}% apart" if diff is not None else "n/a")
            lines.append(f"Onchain supply {supply:,.0f} vs CoinGecko {cg_sup or 0:,.0f} ({agree})")
            lines.append(f"Mint authority {'revoked' if not ma else 'LIVE'} (CoinGecko: {ia.get('mint_authority') or 'n/a'}) · freeze authority {'revoked' if not fa else 'LIVE'} (CoinGecko: {ia.get('freeze_authority') or 'n/a'})")
            rpc_d.update({"supply": supply, "mint_auth": bool(ma), "freeze_auth": bool(fa)})
            ts_ = ((big or {}).get("value") or {})
            slot = (((acc or {}).get("context") or {}).get("slot"))
            if ts_.get("amount") is not None:
                same = int(ts_["amount"]) == int(pinfo.get("supply") or 0)
                lines.append(f"getTokenSupply at slot {slot:,}: {int(ts_['amount']) / 10 ** dec:,.0f} ({'agrees with the mint account' if same else 'changed between calls'})")
            prog = (((acc or {}).get("value") or {}).get("owner") or "")
            lines.append("Token program: " + ("Token-2022" if prog.startswith("TokenzQd") else "SPL Token" if prog.startswith("Tokenkeg") else prog))
        else:
            lines.append("Public Solana RPC did not answer; onchain cross-check skipped.")
        S_rpc = run.step("Solana RPC cross-check", "Solana RPC", f"getAccountInfo(jsonParsed) + getTokenSupply @ {host_a}", at_a, ok, lines, int((time.time() - t0) * 1000))
        yield S_rpc

    # 9. rule engine ------------------------------------------------------------------------
    rpc_d["top10_cg"] = fnum(hold.get("top_10"))
    note = explain(sym, move, main_pool, fake_res, b24, s24, new_pools, new_share, reserve_all, vol24_all, ohlcv, tr, cat, sol, rpc_d,
                   {"pools": S_pools["n"], "ohlcv": S_ohlcv["n"], "trades": S_tr["n"], "cat": S_cat["n"], "mkt": S_mkt["n"], "tok": S_tok["n"], "rpc": S_rpc["n"]})
    note.update({"type": "note", "generated_at": now_iso(), "elapsed_ms": int((time.time() - t_all) * 1000), "engine": "rule-based (no LLM)"})
    yield note


def explain(sym, move, mp, fake_res, b24, s24, new_pools, new_share, reserve_all, vol24_all, oh, tr, cat, sol, rpc_d, S):
    """Rank likely drivers. Each evidence line carries the step number it cites."""
    up = (move or 0) >= 0
    word = "up" if up else "down"
    sign = 1 if up else -1
    drivers, ruled = [], []
    hh = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%H:00 UTC %b %d")
    am = abs(move or 0)

    if cat and cat["chg"] is not None:
        c = cat["chg"]
        if c * sign > 0 and abs(c) >= 2:
            sc = 40 + min(40, 40 * abs(c) / max(am, 1))
            drivers.append({"label": "Category-wide move", "score": sc, "ev": [[f"{cat['name']} ({cat['kind']}) moved {pct(c)} in 24h, same direction as {sym} ({pct(move)})", S["cat"]]]})
        else:
            ruled.append([f"Not a category move: {cat['name']} moved {pct(c)} while {sym} moved {pct(move)}", S["cat"]])
    else:
        ruled.append(["No category data to compare against", S["cat"]])
    if sol is not None:
        if sol * sign > 0 and abs(sol) >= 3:
            drivers.append({"label": "Market-wide move", "score": 30 + min(30, 30 * abs(sol) / max(am, 1)), "ev": [[f"SOL itself moved {pct(sol)} in 24h", S["mkt"]]]})
        else:
            ruled.append([f"Not the broad market: SOL moved {pct(sol)}", S["mkt"]])
    thin = (reserve_all or 0) < 250_000
    if oh.get("ratio"):
        r = oh["ratio"]
        if r >= 2:
            turn = (vol24_all or 0) / reserve_all if reserve_all else 0
            lab = "Volume spike on thin liquidity" if thin and turn >= 3 else "Volume spike"
            ev = [[f"Main-pool volume {usd(oh['vol24'])} in 24h = {r:.1f}x a normal day ({usd(oh['normal'])})", S["ohlcv"]]]
            if lab.endswith("liquidity"):
                ev.append([f"24h volume {usd(vol24_all)} on only {usd(reserve_all)} of liquidity ({turn:.1f}x turnover)", S["tok"]])
            drivers.append({"label": lab, "score": 30 + 8 * min(r, 6), "ev": ev})
        else:
            ruled.append([f"No volume spike: main-pool volume was {r:.1f}x a normal day", S["ohlcv"]])
    if b24 and s24:
        ratio = b24 / s24 if up else s24 / b24
        if ratio >= 1.25:
            drivers.append({"label": "Buy pressure" if up else "Sell pressure", "score": 25 + min(25, 20 * (ratio - 1)),
                            "ev": [[f"{b24:,} buys vs {s24:,} sells across pools in 24h ({ratio:.2f}x more {'buys' if up else 'sells'})", S["pools"]]]})
        else:
            ruled.append([f"Trade count did not lean {word}: {b24:,} buys vs {s24:,} sells", S["pools"]])
    if tr and tr.get("wash"):
        w = tr["top_w"]
        drivers.append({"label": "Same-wallet round trips (bot, arb or wash)", "score": 45, "ev": [[f"The same wallet ({w[:4]}…{w[-4:]}) both bought and sold at least {usd(tr['wash_v'])} in the last {tr['n']} trades, so part of the volume is not new demand", S["trades"]]]})
    elif tr:
        if tr["share"] >= 25 and tr["top_v"] >= 5000:
            w = tr["top_w"]
            drivers.append({"label": f"Single large {tr['side']}er", "score": 30 + 0.5 * tr["share"],
                            "ev": [[f"One wallet ({w[:4]}…{w[-4:]}) did {usd(tr['top_v'])} = {tr['share']:.1f}% of {tr['side']} volume in the last {tr['n']} trades", S["trades"]]]})
        else:
            if tr["share"] >= 25:
                ruled.append([f"No large {tr['side']}er: the top wallet was {tr['share']:.1f}% of {tr['side']} flow, but only {usd(tr['top_v'])} in the last {tr['n']} trades", S["trades"]])
            else:
                ruled.append([f"No single dominant {tr['side']}er: top wallet was {tr['share']:.1f}% ({usd(tr['top_v'])}) of {tr['side']} volume in the last {tr['n']} trades", S["trades"]])
    sig_new = [p for p in new_pools if p["reserve"] >= 50_000]
    if new_pools and (new_share >= 15 or sig_new):
        p0 = max(new_pools, key=lambda p: p["v24"])
        drivers.append({"label": "New pool listed", "score": 35 + min(25, new_share / 2),
                        "ev": [[f"{len(new_pools)} pool(s) created in the last 72h carry {new_share:.1f}% of 24h pool volume; biggest {p0['name']} on {p0['dex']} ({usd(p0['reserve'])} reserve, created {(p0['created'] or '')[:16].replace('T', ' ')} UTC)", S["pools"]]]})
    else:
        ruled.append([f"No meaningful new pool: {len(new_pools)} created in 72h ({new_share:.1f}% of 24h volume)", S["pools"]])
    import math
    lr = lambda p: abs(math.log1p(p / 100)) if p is not None and p > -100 else 0
    if oh.get("chg") and lr(oh["big_pct"]) >= 0.3 * lr(oh["chg"]) and abs(oh["big_pct"]) >= 3 and oh["big_pct"] * sign > 0:
        drivers.append({"label": "Sudden one-hour jump" if up else "Sudden one-hour drop", "score": 25 + min(20, abs(oh["big_pct"])),
                        "ev": [[f"{pct(oh['big_pct'])} in the hour starting {hh(oh['big_ts'])}, out of {pct(oh['chg'])} over 24h of candles", S["ohlcv"]]]})
    if (reserve_all or 0) < 100_000:
        drivers.append({"label": "Thin liquidity amplifies moves", "score": 22, "ev": [[f"Only {usd(reserve_all)} of liquidity across all pools", S["tok"]]]})

    drivers.sort(key=lambda d: -d["score"])
    for d in drivers:
        d["strength"] = "strong" if d["score"] >= 60 else "moderate" if d["score"] >= 42 else "weak"
        d["score"] = round(d["score"])
    if not drivers or (am < 3 and all(d["strength"] == "weak" for d in drivers)):
        drivers.insert(0, {"label": "No clear driver found", "score": 0, "strength": "none", "ev": [[f"{sym} moved {pct(move)} in 24h, and no check crossed its threshold strongly", S["pools"]]]})

    head = [[f"{sym} is {word} {abs(move or 0):.1f}% in 24h on its main pool ({mp['name']}, {usd(mp['reserve'])} reserve)", S["pools"]]]
    if oh.get("start"):
        head.append([f"The move started around {hh(oh['start'])}", S["ohlcv"]])
    flags = []
    if rpc_d.get("mint_auth"):
        flags.append(["Mint authority is still live onchain, so supply can grow", S["rpc"]])
    if rpc_d.get("freeze_auth"):
        flags.append(["Freeze authority is still live onchain", S["rpc"]])
    if fake_res:
        flags.append([f"{len(fake_res)} pool(s) report more reserve than the token's total liquidity, e.g. {fake_res[0]['name']} at {usd(fake_res[0]['reserve'])}", S["pools"]])
    if mp.get("age_h") is not None and mp["age_h"] < 24:
        flags.append([f"The main pool is only {mp['age_h']:.0f}h old, so 24h figures cover less than a day", S["pools"]])
    if (rpc_d.get("top10_cg") or 0) >= 50:
        flags.append([f"Top 10 holders own {rpc_d['top10_cg']:.1f}% of supply", S["cat"]])
    if thin:
        flags.append([f"Liquidity is under $250K ({usd(reserve_all)}), so small flows move price", S["tok"]])
    return {"symbol": sym, "move": move, "headline": head, "drivers": drivers, "ruled_out": ruled, "flags": flags}


async def run_cached(q: str):
    key = "run:" + q.strip().upper()
    hit = cached(key, TTL)
    if hit:
        for ev in hit:
            yield ev
        return
    events = []
    async for ev in agent(q):
        events.append(ev)
        yield ev
    if events and events[-1].get("type") == "note":
        put(key, events)


@app.get("/api/run")
async def run_ep(q: str = Query(..., min_length=2, max_length=60)):
    if not KEY:
        return JSONResponse({"error": "key_not_configured", "message": "COINGECKO_API_KEY is not set on the server."}, status_code=503)

    async def gen():
        try:
            async for ev in run_cached(q):
                yield json.dumps(ev) + "\n"
        except Exception as e:  # noqa: BLE001
            yield json.dumps({"type": "error", "message": f"Agent failed ({type(e).__name__})."}) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"cache-control": "no-store", "x-accel-buffering": "no"})


@app.get("/api/movers")
async def movers():
    if not KEY:
        return JSONResponse({"error": "key_not_configured"}, status_code=503)
    hit = cached("movers", TTL)
    if hit:
        return hit
    async with httpx.AsyncClient(timeout=25) as c:
        j, at, ep = await cg(c, "/onchain/networks/solana/trending_pools", {"duration": "24h", "include": "base_token", "page": 1})
    toks = {t["id"]: t.get("attributes", {}) for t in j.get("included", []) or [] if t.get("type") == "token"}
    seen, out = set(), []
    for it in j.get("data", []) or []:
        a = it.get("attributes", {})
        bid = rel_id(it, "base_token")
        mint = bid.replace("solana_", "")
        if mint in seen or mint in SKIP_MOVERS:
            continue
        r, ch = fnum(a.get("reserve_in_usd")) or 0, fnum((a.get("price_change_percentage") or {}).get("h24"))
        if r < 20_000 or ch is None:
            continue
        seen.add(mint)
        out.append({"mint": mint, "symbol": toks.get(bid, {}).get("symbol") or a.get("name", "?").split("/")[0].strip(), "h24": ch, "reserve": r})
    out.sort(key=lambda x: -abs(x["h24"]))
    return put("movers", {"movers": out[:8], "endpoint": ep, "at": at})


@app.get("/api/health")
async def health(check: int = 0):
    out = {"ok": True, "key_configured": bool(KEY), "engine": "rule-based"}
    if check and KEY:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(API + "/ping", headers={"x-cg-pro-api-key": KEY})
        err = {}
        try:
            err = (r.json().get("status") or {})
        except Exception:  # noqa: BLE001
            pass
        out["upstream"] = {"status": r.status_code, "error_code": err.get("error_code")}
    return out


@app.get("/api/presets")
async def presets():
    return {"presets": PRESETS}


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
