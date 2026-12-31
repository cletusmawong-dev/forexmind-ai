"""ForexMind AI - MT5 bridge (runs on your Windows VPS next to MT5).

Receives trade commands from the cloud backend and executes them on the
MT5 terminal logged in on this machine. Token-protected. Demo-account first.

Run (after installing Python 3.11+ and 'pip install -r requirements.txt',
with MT5 open and logged in, Algo Trading enabled):

    set BRIDGE_TOKEN=choose-a-long-random-string
    python bridge.py

The backend calls:  http://<VPS-IP>:8700/...
"""
from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

import MetaTrader5 as mt5
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from uvicorn import run as uvicorn_run

TOKEN = os.getenv("BRIDGE_TOKEN", "")
PORT = int(os.getenv("BRIDGE_PORT", "8700"))
# Slot 1 keeps the historical bind. Slots 2-5 must not listen on every
# interface; resolve_listen() enforces that when the process starts.
HOST = os.getenv("BRIDGE_HOST", "0.0.0.0")
SLOT = int(os.getenv("BRIDGE_SLOT", "1") or "1")
MAGIC_DEFAULT = 20260914
_logged_in_for = ""

app = FastAPI(title="ForexMind MT5 Bridge")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# One lock per process. Each slot is its own Python process, so this
# lock, the MT5 module, and any terminal handle are never shared with
# another login.
_mt5_lock = threading.RLock()  # REENTRANT: /execute & /partial_close call
                               # _filling_mode() while holding the lock; a plain
                               # Lock self-deadlocks the whole bridge (found by
                               # Phase 3 tests - faulthandler stack proof)


def _auth(token: Optional[str]):
    if not TOKEN or token != TOKEN:
        raise HTTPException(401, "bad bridge token")


def resolve_listen(slot: int, host: str) -> str:
    """Slots 2-5 refuse 0.0.0.0. Slot 1 keeps today's bind so a restart
    of the existing service does not change who can reach port 8700."""
    host = (host or "0.0.0.0").strip()
    if int(slot) >= 2 and host in ("0.0.0.0", "::"):
        raise SystemExit(
            f"slot {slot} must set BRIDGE_HOST=127.0.0.1 "
            "(refusing to listen on every interface)")
    return host


def _login_if_configured() -> None:
    """Call mt5.login only when this process was given a login.

    Slot 1 does not set MT5_LOGIN. The function returns immediately and
    the terminal session that is already open is used, same as before.
    """
    global _logged_in_for
    login = os.getenv("MT5_LOGIN", "").strip()
    password = os.getenv("MT5_PASSWORD", "")
    server = os.getenv("MT5_SERVER", "").strip()
    if not (login and password and server):
        return
    info = mt5.account_info()
    if _logged_in_for == login and info is not None and str(info.login) == str(login):
        return
    path_note = os.getenv("MT5_TERMINAL_PATH", "")
    ok = mt5.login(int(login), password=password, server=server)
    if not ok:
        _logged_in_for = ""
        raise HTTPException(
            503,
            f"mt5.login failed for {login}@{server}"
            + (f" via {path_note}" if path_note else "")
            + f": {mt5.last_error()}")
    _logged_in_for = login


def _ensure() -> None:
    if not mt5.terminal_info():
        terminal = os.getenv("MT5_TERMINAL_PATH", "").strip()
        portable = os.getenv("MT5_PORTABLE", "").strip() in ("1", "true", "yes")
        # mt5.initialize(terminal) LAUNCHES the terminal under this process's
        # Wine env when it is not running yet (slot N owns its own prefix via
        # WINEPREFIX/DISPLAY in the systemd env file) - portable keeps the
        # data folder inside the install dir so two terminals never share one.
        if terminal and portable:
            ok = mt5.initialize(terminal, portable=True)
        elif terminal:
            ok = mt5.initialize(terminal)
        else:
            ok = mt5.initialize()
        if not ok:
            raise HTTPException(503, f"MT5 terminal not reachable: {mt5.last_error()}")
        global _logged_in_for
        _logged_in_for = ""
    _login_if_configured()


# retryable broker/transient retcodes (owner brief 2026-12-31: up to 3
# attempts on a FRESH price; a real reject breaks immediately)
def _retryable(retcode: int) -> bool:
    for name, fb in (("TRADE_RETCODE_REQUOTE", 10004),
                     ("TRADE_RETCODE_PRICE_CHANGED", 10020),
                     ("TRADE_RETCODE_PRICE_OFF", 10021),
                     ("TRADE_RETCODE_TIMEOUT", 10012),
                     ("TRADE_RETCODE_NO_CONNECTION", 10031),
                     ("TRADE_RETCODE_CONNECTION", 10031)):
        if retcode == int(getattr(mt5, name, fb)):
            return True
    return False


def _build_deal_request(symbol: str, is_buy: bool, lots: float, sl: float,
                        tp: float, deviation: int, magic: int, comment: str,
                        price: float, digits: int) -> dict:
    """The exact market-order request /execute sends - shared with
    /order_check so the dry run tests the REAL payload."""
    return {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": symbol,
        "volume": lots,
        "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
        "price": round(float(price), digits),
        # MT5 wants 0.0 for "absent", not None (None -> order_send returns
        # None with 'Invalid "tp" argument')
        "sl": round(float(sl or 0.0), digits),
        "tp": round(float(tp or 0.0), digits),
        "deviation": deviation,
        "magic": magic,
        "comment": comment[:31],   # MT5 comment limit
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling_mode(symbol),
    }


# symbol aliases: brokers name indices differently (Exness: USTEC / US100)
def parse_symbol_aliases(raw):
    """SYMBOL_ALIASES env -> dict. Format: "NAS100=USTEC,US100;XAUUSD=XAUUSD.m".
    Lets broker suffixes/alt names be configured WITHOUT editing code on the
    VPS. Junk segments are skipped; whitespace tolerated; keys uppercased."""
    out = {}
    for seg in (raw or "").split(";"):
        seg = seg.strip()
        if not seg or "=" not in seg:
            continue
        market, _, names = seg.partition("=")
        market = market.strip().upper()
        cands = [n.strip() for n in names.split(",") if n.strip()]
        if market and cands:
            out[market] = cands
    return out


ALIASES = {
    "NAS100": ["NAS100", "USTEC", "US100", "NAS100.cash", "USTEC.cash", "NDX100"],
    "XAUUSD": ["XAUUSD", "GOLD", "XAUUSD.m"],
    # NEW BOOK v2 (IMPLEMENTATION_GUIDE-2 section 2): canonical US100/BTCUSD;
    # exact broker name resolves first, these are the fallbacks.
    "US100": ["US100", "USTEC", "USTEC.cash", "NAS100", "NAS100.cash", "NDX100"],
    "BTCUSD": ["BTCUSD", "BTCUSD.cash", "BTCUSD.m", "BTC/USD"],
}

# env-configurable broker suffixes (SS29): set e.g.
# SYMBOL_ALIASES="XAUUSD=XAUUSDm;EURUSD=EURUSDm" before starting the bridge.
ALIASES.update(parse_symbol_aliases(os.getenv("SYMBOL_ALIASES", "")))


def resolve_symbol(market: str) -> str:
    """Exact broker name -> configured aliases -> prefix match. NEVER falls
    back to a different instrument: a failed resolution raises and the error
    names the requested symbol (owner brief 2026-10-24 s.1)."""
    want = market.upper()
    with _mt5_lock:
        _ensure()
        info = mt5.symbol_info(want)
        if info is not None:
            return want
        candidates = ALIASES.get(want, [want])
        all_syms = mt5.symbols_get() or []
        names = [s.name for s in all_syms]
        for cand in candidates:
            for n in names:
                if n.upper() == cand.upper():
                    return n
        for cand in candidates:          # suffix convention: BROKER + "m"/".m"/"pro"/...
            for n in names:
                if n.upper().startswith(cand.upper()):
                    print(f"[bridge] symbol '{market}' resolved via prefix to broker '{n}'", flush=True)
                    return n
    print(f"[bridge] SYMBOL RESOLUTION FAILED for '{market}' - no order sent", flush=True)
    raise HTTPException(404, f"no MT5 symbol matches '{market}' - order refused; "
                             f"configure SYMBOL_ALIASES for this broker naming")


def normalize_lots(symbol: str, lots: float) -> float:
    with _mt5_lock:
        info = mt5.symbol_info(symbol)
    if info is None:
        return lots
    step = info.volume_step or 0.01
    lots = max(info.volume_min or 0.01, min(info.volume_max or 100.0, lots))
    return round(int(lots / step + 1e-9) * step, 8)


def _filling_mode(symbol: str) -> int:
    """Pick a filling mode the symbol actually allows (Exness is usually IOC)."""
    with _mt5_lock:
        info = mt5.symbol_info(symbol)
    allowed = getattr(info, "filling_mode", 2) if info else 2   # bitmask 1=FOK 2=IOC
    if allowed & 2:
        return mt5.ORDER_FILLING_IOC
    if allowed & 1:
        return mt5.ORDER_FILLING_FOK
    return mt5.ORDER_FILLING_RETURN


class OrderIn(BaseModel):
    signal_id: str
    symbol: str            # app market name (EURUSD, NAS100, ...) - resolved on the VPS
    direction: str         # BUY | SELL
    lots: float
    sl: float
    tp: Optional[float] = None
    magic: int = MAGIC_DEFAULT
    deviation: int = 30


@app.get("/health")
def health(x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        t = mt5.terminal_info()
        a = mt5.account_info()
    return {"ok": True, "slot": SLOT, "terminal": {"name": t.name, "connected": t.connected,
                                     "trade_allowed": t.trade_allowed},
            "account": {"login": a.login, "server": a.server, "currency": a.currency,
                        "balance": a.balance, "equity": a.equity, "leverage": a.leverage}}


@app.get("/account")
def account(x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        a = mt5.account_info()
        if a is None:
            raise HTTPException(503, "account info unavailable")
    return {"login": a.login, "server": a.server, "currency": a.currency,
            "balance": a.balance, "equity": a.equity, "leverage": a.leverage,
            "margin_free": a.margin_free}


@app.get("/symbol_info")
def symbol_info_ep(market: str, x_bridge_token: Optional[str] = Header(None)):
    """Broker contract truth for one symbol (mt5.symbol_info) - tick value,
    tick size, lot constraints. The cloud sizes positions from THIS (the
    same values the owner's reference manager uses) so a stale static
    pip-table can never oversize an order again (postmortem 2026-10-30:
    NAS100 risked $482 instead of $50 on the migrated broker)."""
    _auth(x_bridge_token)
    sym = resolve_symbol(market)          # raises 404 on no-match
    # a freshly logged-in terminal often does not carry the symbol in its
    # Market Watch yet - select it (True = add if missing), then read
    if not mt5.symbol_select(sym, True):
        raise HTTPException(404, f"symbol not available on this terminal: {sym}")
    info = mt5.symbol_info(sym)
    if info is None:
        raise HTTPException(404, f"symbol not available on this terminal: {sym}")
    # trade_mode name map (mt5.SYMBOL_TRADE_MODE_* values are stable ints)
    _tm_names = {0: "disabled", 1: "longonly", 2: "shortonly", 3: "closeonly", 4: "full"}
    try:
        tm_val = int(getattr(info, "trade_mode", 0) or 0)
    except (TypeError, ValueError):
        tm_val = 0
    return {"symbol": info.name, "point": info.point,
            "digits": int(getattr(info, "digits", 5) or 5),
            "visible": bool(getattr(info, "visible", False)),
            "trade_mode": tm_val,
            "trade_mode_name": _tm_names.get(tm_val, str(tm_val)),
            "filling_mask": int(getattr(info, "filling_mode", 0) or 0),
            "trade_tick_value": info.trade_tick_value,
            "trade_tick_size": info.trade_tick_size,
            "trade_contract_size": info.trade_contract_size,
            # live broker minimum stop distance (points x point = price):
            # the cloud's stop-tightness gate reads THIS so refusals match
            # what the broker actually accepts right now (retcode 10016)
            "trade_stops_level": int(info.trade_stops_level or 0),
            "stops_level_price": float(info.trade_stops_level or 0) * info.point,
            "freeze_level_price": float(int(getattr(info, "trade_freeze_level", 0) or 0)) * info.point,
            "currency_profit": str(getattr(info, "currency_profit", "") or ""),
            "volume_min": info.volume_min, "volume_max": info.volume_max,
            "volume_step": info.volume_step}


@app.post("/login")
def login(body: dict, x_bridge_token: Optional[str] = Header(None)):
    """Log this terminal into an account WITHOUT the GUI (owner brief
    2026-12-31: terminal 1 -> 963812, terminal 2 -> the challenge account).

    Body: {login, password, server}. The password is NEVER logged and never
    echoed back. After a successful login the account snapshot is returned
    so the caller can verify login/equity in one round trip."""
    _auth(x_bridge_token)
    try:
        login_id = int(str(body.get("login") or "").strip())
    except (TypeError, ValueError):
        raise HTTPException(400, "login must be numeric")
    password = str(body.get("password") or "")
    server = str(body.get("server") or "").strip()
    if not password or not server:
        raise HTTPException(400, "password and server are required")
    with _mt5_lock:
        _ensure()
        global _logged_in_for
        ok = mt5.login(login_id, password=password, server=server)
        if not ok:
            raise HTTPException(403, f"mt5.login failed for {login_id}@{server}: {mt5.last_error()}")
        _logged_in_for = str(login_id)
        a = mt5.account_info()
        if a is None:
            raise HTTPException(503, "login ok but account_info unavailable")
    return {"ok": True, "login": a.login, "server": a.server,
            "balance": a.balance, "equity": a.equity}


@app.post("/order_check")
def order_check(body: dict, x_bridge_token: Optional[str] = Header(None)):
    """DRY-RUN order validation (mt5.order_check) - NO order is sent.

    Body: {market, direction, lots, sl, tp?, magic?, deviation?, limit_price?}.
    When limit_price is present a PENDING limit request is checked instead of
    a market deal. Returns the broker's verdict: retcode 0 = would pass."""
    _auth(x_bridge_token)
    symbol = resolve_symbol(str(body.get("market") or ""))
    direction = str(body.get("direction") or "BUY").upper()
    if direction not in ("BUY", "SELL"):
        raise HTTPException(400, "direction must be BUY or SELL")
    is_buy = direction == "BUY"
    limit_price = body.get("limit_price")
    with _mt5_lock:
        _ensure()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise HTTPException(404, f"symbol_info failed for {symbol}")
        if not info.visible:
            mt5.symbol_select(symbol, True)
            info = mt5.symbol_info(symbol)
        lots = normalize_lots(symbol, float(body.get("lots") or 0))
        digits = int(getattr(info, "digits", 5) or 5)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise HTTPException(503, f"no tick for {symbol} (market closed?)")
        if limit_price:
            price = float(limit_price)
            req = {
                "action": mt5.TRADE_ACTION_PENDING,
                "symbol": symbol,
                "volume": lots,
                "type": mt5.ORDER_TYPE_BUY_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_LIMIT,
                "price": round(price, digits),
                "sl": round(float(body.get("sl") or 0.0), digits),
                "tp": round(float(body.get("tp") or 0.0), digits),
                "magic": int(body.get("magic") or MAGIC_DEFAULT),
                "comment": str(body.get("comment") or "order_check")[:31],
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": _filling_mode(symbol),
            }
        else:
            price = tick.ask if is_buy else tick.bid
            # reuse the EXACT hardening /execute applies (stops auto-fit with
            # lot rescale) so the dry run tests the final payload
            req = _build_deal_request(
                symbol, is_buy, lots,
                float(body.get("sl") or 0.0), float(body.get("tp") or 0.0),
                int(body.get("deviation") or 30), int(body.get("magic") or MAGIC_DEFAULT),
                str(body.get("comment") or "order_check"), price, digits)
            stl = max(int(getattr(info, "trade_stops_level", 0) or 0),
                      int(getattr(info, "trade_freeze_level", 0) or 0)) \
                  * float(getattr(info, "point", 0.0) or 0.0)
            if stl > 0:
                sl_orig = req["sl"]
                if req["sl"] and abs(req["price"] - req["sl"]) < stl:
                    req["sl"] = round(req["price"] - stl * 1.15 if is_buy
                                      else req["price"] + stl * 1.15, digits)
                if req["tp"] and abs(req["tp"] - req["price"]) < stl:
                    req["tp"] = round(req["price"] + stl * 1.15 if is_buy
                                      else req["price"] - stl * 1.15, digits)
                if req["sl"] and sl_orig and abs(req["sl"] - sl_orig) > 1e-12:
                    _od, _nd = abs(req["price"] - sl_orig), abs(req["price"] - req["sl"])
                    if _od > 0 and _nd > _od:
                        req["volume"] = normalize_lots(symbol, lots * (_od / _nd))
        res = mt5.order_check(req)
        if res is None:
            return {"ok": False, "retcode": -1,
                    "comment": f"order_check returned None: {mt5.last_error()}",
                    "request": {k: req[k] for k in ("symbol", "volume", "type", "price", "sl", "tp")}}
        return {"ok": int(res.retcode) == 0, "retcode": int(res.retcode),
                "comment": str(res.comment or ""),
                "request": {k: req[k] for k in ("symbol", "volume", "type", "price", "sl", "tp")}}


@app.get("/quote")
def quote(market: str, x_bridge_token: Optional[str] = Header(None)):
    """Live bid/ask straight from the terminal (symbol_info_tick).

    The cloud reads this immediately BEFORE submitting an order so lot size
    is computed against the price the order will actually fill at, and so a
    spread-widened entry that would break the setup's R:R is refused before
    it reaches the broker (owner brief 2026-10-28)."""
    _auth(x_bridge_token)
    symbol = resolve_symbol(market)
    with _mt5_lock:
        _ensure()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise HTTPException(404, f"symbol_info failed for {symbol}")
        if not info.visible:
            mt5.symbol_select(symbol, True)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None or not tick.bid or not tick.ask:
            raise HTTPException(503, f"no tick for {symbol} (market closed?)")
        return {"symbol": symbol, "bid": float(tick.bid), "ask": float(tick.ask),
                "time": int(getattr(tick, "time", 0) or 0)}


def _existing_order(comment: str, magic: int) -> Optional[dict]:
    """Open position or entry deal in the last 48h with this comment and magic.

    Called under _mt5_lock. A read failure raises 503 so the caller does not
    send blind. No match returns None and the order proceeds."""
    want = (comment or "")[:31]
    if not want:
        return None
    try:
        positions = list(mt5.positions_get() or [])
    except Exception as exc:
        raise HTTPException(503, f"cannot read positions before send: {exc}")
    for p in positions:
        if (str(getattr(p, "comment", "") or "")[:31] == want
                and int(getattr(p, "magic", 0) or 0) == int(magic)):
            return {"ticket": getattr(p, "ticket", None),
                    "position_id": getattr(p, "ticket", None),
                    "volume": getattr(p, "volume", None),
                    "price": getattr(p, "price_open", None)}
    try:
        frm = datetime.now(timezone.utc) - timedelta(hours=48)
        deals = list(mt5.history_deals_get(frm, datetime.now(timezone.utc)) or [])
    except Exception as exc:
        raise HTTPException(503, f"cannot read deals before send: {exc}")
    for d in deals:
        if int(getattr(d, "entry", 0) or 0) != 0:
            continue
        if (str(getattr(d, "comment", "") or "")[:31] == want
                and int(getattr(d, "magic", 0) or 0) == int(magic)):
            return {"ticket": getattr(d, "order", None) or getattr(d, "position_id", None),
                    "position_id": getattr(d, "position_id", None),
                    "volume": getattr(d, "volume", None),
                    "price": getattr(d, "price", None)}
    return None


@app.post("/execute")
def execute(order: OrderIn, x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    symbol = resolve_symbol(order.symbol)
    with _mt5_lock:
        _ensure()
        prior = _existing_order((order.signal_id or "")[:31], int(order.magic))
        if prior:
            return {"ok": True, "duplicate": True, "symbol": symbol,
                    "retcode": mt5.TRADE_RETCODE_DONE, **prior}
        info = mt5.symbol_info(symbol)
        if info is None:
            raise HTTPException(404, f"symbol_info failed for {symbol}")
        if not info.visible:
            mt5.symbol_select(symbol, True)
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise HTTPException(503, f"no tick for {symbol} (market closed?)")
        is_buy = order.direction.upper() == "BUY"
        price = tick.ask if is_buy else tick.bid
        digits = int(getattr(info, "digits", 5) or 5)

        def _norm(px: float) -> float:
            """Broker expects prices AT the symbol's tick size (owner brief
            2026-10-24 s.2). Rounding to digits changes nothing meaningful -
            it strips sub-point float noise so valid orders don't die on
            retcode 10016 'Invalid stops'. Levels are never moved."""
            return round(float(px), digits)

        req = _build_deal_request(symbol, is_buy, normalize_lots(symbol, order.lots),
                                  order.sl or 0.0, order.tp or 0.0,
                                  order.deviation, order.magic,
                                  order.signal_id or "", price, digits)
        # HARDENING 2026-12-28 (owner: "no trade refused"): broker minimum
        # stop/freeze distance - if SL/TP sits inside it, push it to 1.15x
        # the minimum on the CORRECT side. Levels keep their direction and
        # meaning; the alternative is a guaranteed 10016 refusal.
        stl = max(int(getattr(info, "trade_stops_level", 0) or 0),
                  int(getattr(info, "trade_freeze_level", 0) or 0)) \
              * float(getattr(info, "point", 0.0) or 0.0)
        if stl > 0:
            sl_orig = req["sl"]
            if req["sl"] and abs(req["price"] - req["sl"]) < stl:
                req["sl"] = _norm(req["price"] - stl * 1.15 if is_buy
                                  else req["price"] + stl * 1.15)
            if req["tp"] and abs(req["tp"] - req["price"]) < stl:
                req["tp"] = _norm(req["price"] + stl * 1.15 if is_buy
                                  else req["price"] - stl * 1.15)
            # OWNER DIRECTIVE 2026-12-30 (#3): a wider stop at the same lots
            # would risk MORE than intended - rescale lots so the dollar
            # risk stays exactly what was computed (orig_dist/new_dist).
            if req["sl"] and sl_orig and abs(req["sl"] - sl_orig) > 1e-12:
                _od, _nd = abs(req["price"] - sl_orig), abs(req["price"] - req["sl"])
                if _od > 0 and _nd > _od:
                    _scaled = normalize_lots(symbol, order.lots * (_od / _nd))
                    if _scaled < (getattr(info, "volume_min", 0.01) or 0.01):
                        raise HTTPException(400, (
                            f"stop auto-fit widened SL {sl_orig}->{req['sl']}; even the "
                            f"minimum lot {_scaled} would exceed the intended risk - "
                            "skipping per the risk rule (never exceed intended $ risk)"))
                    req["volume"] = _scaled
        res = mt5.order_send(req)
        # OWNER BRIEF 2026-12-31: up to 3 attempts total on a FRESH price for
        # requote / price-changed / price-off / timeout / connection retcodes.
        # Levels are never moved between attempts (a fresh price is the fix).
        _attempts = 1
        while (res is not None and _attempts < 3
               and _retryable(int(getattr(res, "retcode", 0)))):
            _attempts += 1
            tick2 = mt5.symbol_info_tick(symbol)
            if tick2 is None:
                break
            req["price"] = _norm(tick2.ask if is_buy else tick2.bid)
            res = mt5.order_send(req)
    if res is None:
        raise HTTPException(503, f"order_send returned None: {mt5.last_error()}")
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        if res.retcode == 10016:   # Invalid stops - report the exact geometry
            stops = float(getattr(info, "trade_stops_level", 0) or 0) * float(getattr(info, "point", 0.0) or 0.0)
            raise HTTPException(400, f"MT5 retcode 10016 Invalid stops on {symbol} "
                                     f"(digits {digits}): sl={req['sl']} tp={req['tp']} "
                                     f"price={req['price']} min_stop_distance={stops}")
        raise HTTPException(400, f"MT5 retcode {res.retcode}: {res.comment}")
    return {"ok": True, "ticket": res.order,
            # Exness fills res.order; res.position may be 0/None on market
            # orders - on hedging accounts the position id equals the
            # opening order ticket (verified live in the P12 matrix)
            "position_id": getattr(res, "position", None) or res.order,
            "volume": res.volume, "price": res.price,
            "symbol": symbol, "retcode": res.retcode, "attempts": _attempts}


# ---------------------------------------------------------------------------
# position management (AI trade-manager primitives - cloud drives these)
# ---------------------------------------------------------------------------
def validate_sl_modify(is_buy: bool, new_sl: float, bid: float, ask: float,
                       stops_dist: float) -> Optional[str]:
    """Broker-rule check for an SL move. Pure function (no MT5 calls).

    stops_dist = (trade_stops_level * point) in PRICE units. Returns an error
    string, or None when the new SL is legal on the correct side of price."""
    if new_sl is None or new_sl <= 0:
        return "sl must be positive"
    if is_buy:
        if new_sl >= bid:
            return f"SL {new_sl} must be below current bid {bid} for a BUY position"
        if bid - new_sl < stops_dist:
            return f"SL too close to price - broker minimum distance {stops_dist}"
    else:
        if new_sl <= ask:
            return f"SL {new_sl} must be above current ask {ask} for a SELL position"
        if new_sl - ask < stops_dist:
            return f"SL too close to price - broker minimum distance {stops_dist}"
    return None


def split_partial(volume_req: Optional[float], fraction: Optional[float],
                  pos_vol: float, step: float, vmin: float, vmax: float
                  ) -> Tuple[float, bool, Optional[str]]:
    """Decide the volume for a partial close. Pure function.

    Returns (volume, closes_full, error). Floors to the lot step (never rounds
    a partial UP beyond what was asked), clamps to [vmin, vmax]. A request at
    or above the position volume closes it fully; a position smaller than
    2 x vmin cannot be split."""
    if volume_req is None and fraction is None:
        return 0.0, False, "volume or fraction required"
    if volume_req is None:
        if not (0.0 < float(fraction) < 1.0):
            return 0.0, False, "fraction must be strictly between 0 and 1"
        volume_req = pos_vol * float(fraction)
    volume_req = float(volume_req)
    if volume_req <= 0:
        return 0.0, False, "volume must be positive"
    if pos_vol < 2 * vmin and volume_req < pos_vol:
        return 0.0, False, f"position {pos_vol} lots is too small to split (broker min lot {vmin})"
    # NEVER round a partial UP beyond what was asked: floor to the lot step,
    # cap at vmax; a floored volume below vmin is REJECTED, not bumped up.
    vol = math.floor(volume_req / step + 1e-9) * step if step > 0 else volume_req
    vol = min(vmax, vol)
    if vol >= pos_vol:
        return pos_vol, True, None
    if vol < vmin:
        return 0.0, False, f"requested volume floors below broker minimum {vmin} - increase it"
    return round(vol, 8), False, None


class SLIn(BaseModel):
    ticket: int
    sl: float


@app.post("/modify_sl")
def modify_sl(body: SLIn, x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        ps = mt5.positions_get(ticket=body.ticket) or ()
        if not ps:
            raise HTTPException(404, f"position {body.ticket} not found")
        p = ps[0]
        tick = mt5.symbol_info_tick(p.symbol)
        if tick is None:
            raise HTTPException(503, f"no tick for {p.symbol}")
        info = mt5.symbol_info(p.symbol)
        point = float(getattr(info, "point", 0.0) or 0.0)
        stops_dist = (float(getattr(info, "trade_stops_level", 0) or 0)) * point
        err = validate_sl_modify(p.type == 0, body.sl, tick.bid, tick.ask, stops_dist)
        if err:
            raise HTTPException(400, err)
        # TRADE_ACTION_SLTP sets BOTH stops - pass the existing TP through
        # unchanged so a TP is never accidentally cleared.
        req = {"action": mt5.TRADE_ACTION_SLTP, "symbol": p.symbol,
               "position": body.ticket, "sl": body.sl, "tp": p.tp}
        res = mt5.order_send(req)
    if res is None:
        raise HTTPException(503, f"order_send returned None: {mt5.last_error()}")
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(400, f"MT5 retcode {res.retcode}: {res.comment}")
    return {"ok": True, "ticket": body.ticket, "sl": body.sl, "tp": p.tp}


class PartialCloseIn(BaseModel):
    ticket: int
    volume: Optional[float] = None    # absolute lots to close
    fraction: Optional[float] = None  # 0<f<1 of the position volume


@app.post("/partial_close")
def partial_close(body: PartialCloseIn, x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        ps = mt5.positions_get(ticket=body.ticket) or ()
        if not ps:
            raise HTTPException(404, f"position {body.ticket} not found")
        p = ps[0]
        info = mt5.symbol_info(p.symbol)
        tick = mt5.symbol_info_tick(p.symbol)
        if info is None or tick is None:
            raise HTTPException(503, f"symbol/tick unavailable for {p.symbol}")
        vol, closes_full, err = split_partial(body.volume, body.fraction,
                                              float(p.volume),
                                              float(info.volume_step or 0.01),
                                              float(info.volume_min or 0.01),
                                              float(info.volume_max or 100.0))
        if err:
            raise HTTPException(400, err)
        is_buy = p.type == 0
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol,
               "volume": vol,
               "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
               "position": body.ticket,
               "price": tick.bid if is_buy else tick.ask,
               "deviation": 30, "magic": p.magic, "comment": "fxm-manage",
               "type_time": mt5.ORDER_TIME_GTC, "type_filling": _filling_mode(p.symbol)}
        res = mt5.order_send(req)
    if res is None:
        raise HTTPException(503, f"order_send returned None: {mt5.last_error()}")
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(400, f"MT5 retcode {res.retcode}: {res.comment}")
    return {"ok": True, "ticket": body.ticket, "closed_volume": vol,
            "remaining_volume": round(float(p.volume) - vol, 8),
            "closes_full": closes_full, "price": res.price}


@app.post("/pending")
def pending_order(body: dict, x_bridge_token: Optional[str] = Header(None)):
    """PLACE a pending LIMIT order (trade manager, IMPLEMENTATION_GUIDE-2
    section 4). Body: signal_id, symbol(app market), direction, lots,
    limit_price, sl, tp(optional). GTC - expiry/cancel is the MANAGER's
    job (restart-safe, persisted in the signal doc)."""
    _auth(x_bridge_token)
    symbol = resolve_symbol(str(body.get("symbol") or ""))
    is_buy = str(body.get("direction") or "").upper() == "BUY"
    price = float(body.get("limit_price") or 0)
    if price <= 0:
        raise HTTPException(422, "limit_price missing")
    with _mt5_lock:
        _ensure()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise HTTPException(404, f"symbol_info failed for {symbol}")
        if not info.visible:
            mt5.symbol_select(symbol, True)
        digits = int(getattr(info, "digits", 5) or 5)

        def _n(px: float) -> float:
            return round(float(px), digits)
        req = {
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": normalize_lots(symbol, float(body.get("lots") or 0)),
            "type": mt5.ORDER_TYPE_BUY_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_LIMIT,
            "price": _n(price),
            "sl": _n(float(body.get("sl") or 0.0)),
            "tp": _n(float(body.get("tp") or 0.0)),
            "deviation": 30,
            "magic": int(body.get("magic") or MAGIC_DEFAULT),
            "comment": str(body.get("signal_id") or "")[:31],
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": _filling_mode(symbol),
        }
        res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(400, f"pending failed: {res.comment if res else mt5.last_error()} "
                                 f"(retcode {getattr(res, 'retcode', None)})")
    return {"ok": True, "ticket": res.order, "price": _n(price),
            "volume": req["volume"], "sl": req["sl"], "tp": req["tp"]}


@app.post("/cancel_order")
def cancel_order(body: dict, x_bridge_token: Optional[str] = Header(None)):
    """REMOVE a pending order by ticket (manager expiry / SL-touched cancel)."""
    _auth(x_bridge_token)
    ticket = int(body.get("ticket") or 0)
    with _mt5_lock:
        _ensure()
        req = {"action": mt5.TRADE_ACTION_REMOVE, "order": ticket}
        res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(400, f"cancel failed: {res.comment if res else mt5.last_error()}")
    return {"ok": True, "cancelled": ticket}


@app.get("/orders")
def orders(x_bridge_token: Optional[str] = Header(None)):
    """Pending orders snapshot (manager fill/cancel detection)."""
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        os_ = mt5.orders_get() or []
    return {"orders": [{"ticket": o.ticket, "symbol": o.symbol,
                        "type": "BUY_LIMIT" if o.type == mt5.ORDER_TYPE_BUY_LIMIT
                                else ("SELL_LIMIT" if o.type == mt5.ORDER_TYPE_SELL_LIMIT else str(o.type)),
                        "volume_initial": o.volume_initial, "price_open": o.price_open,
                        "sl": o.sl, "tp": o.tp, "comment": o.comment,
                        "magic": o.magic, "time_setup": o.time_setup} for o in os_]}


@app.get("/positions")
def positions(x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    with _mt5_lock:
        _ensure()
        ps = mt5.positions_get() or []
    return {"positions": [{"ticket": p.ticket, "symbol": p.symbol, "volume": p.volume,
                           "type": "BUY" if p.type == 0 else "SELL", "price_open": p.price_open,
                           "price_current": p.price_current, "sl": p.sl, "tp": p.tp,
                           "profit": p.profit, "comment": p.comment,
                           "magic": p.magic, "time": p.time} for p in ps]}


@app.post("/close")
def close(body: dict, x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    ticket = int(body.get("ticket") or 0)
    with _mt5_lock:
        _ensure()
        ps = mt5.positions_get(ticket=ticket) or ()
        if not ps:
            raise HTTPException(404, f"position {ticket} not found")
        p = ps[0]
        tick = mt5.symbol_info_tick(p.symbol)
        is_buy = p.type == 0
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": p.symbol,
               "volume": p.volume, "type": mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY,
               "position": ticket, "price": tick.bid if is_buy else tick.ask,
               "deviation": 30, "magic": p.magic, "comment": "fxm-close",
               "type_time": mt5.ORDER_TIME_GTC, "type_filling": _filling_mode(p.symbol)}
        res = mt5.order_send(req)
    if res is None or res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(400, f"close failed: {res.comment if res else mt5.last_error()}")
    return {"ok": True, "ticket": res.order}


# app timeframe -> MT5 timeframe constant
APP_TF = {"1M": "M1", "5M": "M5", "15M": "M15", "30M": "M30", "1H": "H1", "4H": "H4", "1D": "D1",
          "M5": "M5", "M15": "M15", "M30": "M30", "H1": "H1", "H4": "H4", "D1": "D1"}


@app.get("/rates")
def rates(market: str, tf: str = Query("15M"), count: int = Query(400),
          before: Optional[int] = Query(None),
          x_bridge_token: Optional[str] = Header(None)):
    """Closed OHLCV candles straight from the terminal (broker ground truth).

    The cloud uses this as the market-data source whenever the VPS bridge is
    connected, so charts/strategies price off the SAME feed the trades execute
    on (Twelve Data remains the fallback for non-VPS setups). Only CLOSED
    candles are returned - the forming bar is dropped here AND re-checked in
    the cloud.

    Deep history (gold D1-regime strategies need >=10k 15M bars):
      * count up to 30000 - CopyRates reads the terminal's local history,
        so a deep request is one fast local call (older builds capped 1500)
      * before=<epoch sec UTC> returns bars STRICTLY OLDER than that time
        (pages never overlap), which the cloud stitches backwards. Deep
        paging serves the same bars the trades execute on."""
    _auth(x_bridge_token)
    tfk = APP_TF.get(tf.upper())
    mt5_tf = getattr(mt5, "TIMEFRAME_" + tfk, None) if tfk else None
    if mt5_tf is None:
        raise HTTPException(422, f"unsupported timeframe {tf}")
    count = max(60, min(int(count), 30000))
    symbol = resolve_symbol(market)
    with _mt5_lock:
        _ensure()
        mt5.symbol_select(symbol, True)
        if before:
            tf_min = {"M1": 1, "M5": 5, "M15": 15, "M30": 30,
                      "H1": 60, "H4": 240, "D1": 1440}.get(tfk, 15)
            b_dt = datetime.fromtimestamp(int(before), tz=timezone.utc)
            f_dt = b_dt - timedelta(minutes=tf_min * (count + 4))
            rr = mt5.copy_rates_range(symbol, mt5_tf, f_dt, b_dt)
            rr = [r for r in (rr or ()) if int(r["time"]) < int(before)][-count:]
            if not rr:
                return {"ok": True, "symbol": symbol, "tf": tfk, "bars": []}
        else:
            rr = mt5.copy_rates_from_pos(symbol, mt5_tf, 0, count + 1)
    if rr is None or len(rr) < 60:
        raise HTTPException(503, f"no rates for {symbol} {tfk}: {mt5.last_error()}")
    bars = [{"ts": int(r["time"]), "o": float(r["open"]), "h": float(r["high"]),
             "l": float(r["low"]), "c": float(r["close"]), "v": float(r["tick_volume"] or 0)}
            for r in rr]
    if before:
        pass                      # historical page: every bar is already closed
    elif len(bars) > 1:
        bars = bars[:-1]          # forming candle - never feed it to strategies
    return {"ok": True, "symbol": symbol, "tf": tfk, "bars": bars}


@app.get("/deals")
def deals(since: int = Query(0), x_bridge_token: Optional[str] = Header(None)):
    _auth(x_bridge_token)
    frm = datetime.fromtimestamp(max(0, since), tz=timezone.utc)
    with _mt5_lock:
        _ensure()
        ds = mt5.history_deals_get(frm, datetime.now(timezone.utc)) or ()
    return {"deals": [{"ticket": d.ticket, "order": d.order, "time": d.time,
                       "symbol": d.symbol, "type": d.type, "entry": d.entry,
                       "volume": d.volume, "price": d.price, "profit": d.profit,
                       "commission": d.commission, "swap": d.swap, "comment": d.comment,
                       "magic": d.magic, "position_id": d.position_id} for d in ds]}


def discover_public_url() -> str:
    """The URL the cloud should call. BRIDGE_PUBLIC_URL wins, then
    tunnel_url.txt, then the newest https URL in the cloudflared log.
    """
    explicit = os.getenv("BRIDGE_PUBLIC_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    here = os.path.dirname(os.path.abspath(__file__))
    file_path = os.getenv("TUNNEL_URL_FILE", os.path.join(here, "tunnel_url.txt"))
    try:
        with open(file_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("http://") or line.startswith("https://"):
                    return line.rstrip("/")
    except OSError:
        pass
    log_path = os.getenv("CLOUDFLARED_LOG", os.path.join(here, "cloudflared.log"))
    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        return ""
    import re
    found = re.findall(r"https://[a-zA-Z0-9.-]+\.trycloudflare\.com", text)
    return found[-1] if found else ""


def register_public_url(url: str) -> bool:
    """POST the current URL to the cloud. No-op without a URL or an API base.
    The token is the same BRIDGE_TOKEN the cloud already expects.
    """
    api = os.getenv("FOREXMIND_API_URL", "").strip().rstrip("/")
    if not url or not api or not TOKEN:
        return False
    import json as _json
    import urllib.request
    body = _json.dumps({"url": url, "slot": SLOT}).encode()
    req = urllib.request.Request(
        f"{api}/api/bridge/register",
        data=body,
        headers={"Content-Type": "application/json", "X-Bridge-Token": TOKEN},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as res:
            return 200 <= res.status < 300
    except Exception:
        return False


def _registration_loop() -> None:
    while True:
        try:
            register_public_url(discover_public_url())
        except Exception:
            pass
        time.sleep(int(os.getenv("BRIDGE_REGISTER_SECONDS", "180") or "180"))


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Set BRIDGE_TOKEN first:  set BRIDGE_TOKEN=your-long-secret")
    host = resolve_listen(SLOT, HOST)
    threading.Thread(target=_registration_loop, name="bridge-register", daemon=True).start()
    print(f"ForexMind MT5 bridge slot {SLOT} listening on {host}:{PORT}")
    uvicorn_run(app, host=host, port=PORT)
