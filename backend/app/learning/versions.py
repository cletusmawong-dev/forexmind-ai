"""Strategy version control (SPEC §26, §27, §41, §52, §53).

* The AI can NEVER apply a strategy change automatically (absolute rule).
* Every approved change creates a new immutable version (v1.0 -> v1.1 ...).
* Every previous version is retained: view / compare / rollback.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..db.store import get_store
from ..strategies import get_strategy


# Retired strategies (user directive 2026-09-30): Zero Lag replaced by the
# ChartPrime Volume Profile + Pivot strategy. The module stays registered so
# signal history, replay and the executor still resolve old signals - but any
# FRESH registry doc is created DISABLED so the engine never scans it. The
# live doc is flipped once (audited PATCH) at deploy time.
# Master-spec section 3: explicit strategy lifecycle registry.
# LIVE       = may execute real MT5 orders (owner account only, all gates apply)
# SLEEPING   = signals stay advisory + research/shadow only - execution is
#              HARD-BLOCKED server-side (mt5.py), never just hidden in the UI
# RETIRED    = frozen: history kept, no signals, no execution
# CANDIDATE / READY_FOR_REVIEW / APPROVED are research-side states owned by
# the Research Lab; a candidate can ONLY reach LIVE via explicit human
# approval recorded in versions (never autonomous).
# Owner spec rule 7 (2026-10-10): live execution stays disabled until the
# implementation passes tests, historical validation and forward demo
# testing. Docs for these strategies are therefore created PAUSED; the
# owner activates them explicitly (Strategies screen / audited PATCH).
START_PAUSED = {
    # NEW BOOK v2 (IMPLEMENTATION_GUIDE-2.md + owner snippet 2026-12-28):
    # the six modules boot PAUSED ("Keep paused until integration tests
    # pass; then activate"). The owner then activates them explicitly from
    # the app/API - activation is an owner step, never automatic.
    "strategy_r16_gold_choch_30m": "awaiting owner activation",
    "strategy_r15_noise_us100": "awaiting owner activation",
    "strategy_r15_noise_btcusd": "awaiting owner activation",
    "strategy_r3_tsmom_h1_limit_v2": "awaiting owner activation",
    "strategy_r3_rsi2_daily_v2": "awaiting owner activation",
    "strategy_dark_venus_fixed_h1_v2": "awaiting owner activation",
}

LIFECYCLE = {
    "strategy_2_ema_atr": "LIVE",
    "strategy_2_supply_demand_fvg": "LIVE",      # new S2 v2.0.0 (2026-10-07)
    "strategy_2_mtf_sweep_bos_retest": "RETIRED",  # old S2 (alias strategy_2_liquidity_structure) - retired 2026-10-07, no usable signals
    "strategy_1_vp_pivots": "SLEEPING",
    "strategy_1_zero_lag": "RETIRED",
}


# Owner's three strategies (2026-11-02) - registered LIVE per the
# implementation note ("use the existing Universal trade manager ladder
# for all three"). The owner's master gates still apply on top: kill
# switch, allowed markets, session/news guards, the $50 risk rule.
LIFECYCLE.update({
    "strategy_mrms_scalper": "LIVE",
    "strategy_pullback_trend": "LIVE",
    "strategy_liquidity_sweep": "LIVE",
})


def lifecycle_of(strategy_id: str) -> str:
    return LIFECYCLE.get(strategy_id or "", "LIVE")


def is_live(strategy_id: str) -> bool:
    return lifecycle_of(strategy_id) == "LIVE"


# Full state set (owner spec 2026-11-02, section 7). States live HERE -
# never inside a strategy module: changing a strategy's state must not
# touch its trading logic. Definitions:
#   LIVE     - approved, may generate executable signals (all gates apply)
#   SHADOW   - runs the real signal engine over recorded candles and
#              collects hypothetical trades (research/shadow.py) - never
#              executes
#   RESEARCH - experiments, backtests, walk-forward only - never executes
#   SLEEPING - monitored/retained for future research, not trading
#   RETIRED  - frozen history; no signals, no execution
ALL_LIFECYCLE_STATES = ("LIVE", "SHADOW", "RESEARCH", "SLEEPING", "RETIRED")


def can_execute(strategy_id: str) -> bool:
    """True only for LIVE. SHADOW/RESEARCH/SLEEPING/RETIRED strategies are
    structurally barred from broker execution (server-side gates in
    mt5.py + pretrade.py refuse every state that is not LIVE)."""
    return lifecycle_of(strategy_id) == "LIVE"


RETIRED_STRATEGIES = {sid: "DISABLED" for sid, st in LIFECYCLE.items()
                      if st == "RETIRED"}


def _bump(version: str) -> str:

    major, minor = version.split(".")
    return f"{major}.{int(minor) + 1}"


def ensure_strategy_docs() -> None:
    """Registers every strategy module in the database with its v1.0 - and
    purges every strategy doc that is NOT registered (owner wipe 2026-10-10:
    the registry is empty, so all strategy docs are removed from the database
    on boot; sleeping, retired or live. Signal history is NOT touched -
    signals/journal carry the strategy name as plain strings)."""
    store = get_store()
    from ..strategies import all_strategies
    registered = set(all_strategies().keys())
    try:
        for doc in store.list("strategies", limit=1000):
            if doc.get("id") not in registered:
                store.delete("strategies", doc.get("id"))
        for doc in store.list("strategy_versions", limit=1000):
            if doc.get("strategy_id") not in registered:
                store.delete("strategy_versions", doc.get("id"))
        for doc in store.list("version_events", limit=1000):
            if doc.get("strategy_id") not in registered:
                store.delete("version_events", doc.get("id"))
    except Exception as e:  # purge must never break boot
        print(f"[ensure_strategy_docs] doc purge failed: {e}")
    for sid, strategy in all_strategies().items():
        # Isolate each strategy: one damaged row must never starve the rest
        # (a stale active:false version row used to 409 the create below and
        # abort the whole loop, so later strategies never got docs).
        try:
            _ensure_single_strategy_doc(store, sid, strategy)
        except Exception as e:  # noqa: BLE001 - reconciliation must survive
            print(f"[ensure_strategy_docs] {sid} skipped: {e}")


def _ensure_single_strategy_doc(store, sid: str, strategy) -> None:
    doc = store.list("strategies", filters={"id": sid}, limit=1)
    if not doc:
        store.create("strategies", {
            "id": sid,
            "name": strategy.name,
            "short_name": strategy.short_name,
            "description": strategy.description,
            "status": (RETIRED_STRATEGIES.get(sid)
                       or ("PAUSED" if sid in START_PAUSED else "ACTIVE")),
                      # ACTIVE | PAUSED | DISABLED
            "active_version": strategy.version,
            # a single-timeframe strategy scans on ITS timeframe (e.g. the
            # 5M scalper) regardless of the user's scan list - the scan
            # fetches this frame and hands the strategy the right bars
            **({"entry_timeframe": strategy.timeframes[0]}
               if len(getattr(strategy, "timeframes", []) or []) == 1 else {}),
        }, doc_id=sid)
    vid = f"{sid}-v{strategy.version}"
    version_row = (store.list("strategy_versions", filters={"id": vid}, limit=1) or [None])[0]
    active = store.list("strategy_versions",
                        filters={"strategy_id": sid, "active": True}, limit=1)
    if version_row is None:
        store.create("strategy_versions", {
            "strategy_id": sid,
            "version": strategy.version,
            "params": dict(strategy.base_params),
            "changes": [],
            "hypothesis_id": None,
            "experiment_id": None,
            "active": True,
            "note": "Original version",
        }, doc_id=vid)
    elif not active:
        # Row exists but nothing marked active (e.g. flipped by a rollback):
        # reactivate it in place instead of colliding with its doc_id - the
        # old plain-create 409ed here and starved every later strategy.
        store.update("strategy_versions", vid, {"active": True})

    # lifecycle reconciliation (audited): RETIRED docs can never keep
    # scanning, and a DISABLED doc of a LIVE strategy is re-enabled -
    # PAUSED (a deliberate human pause) is always respected.
    want = LIFECYCLE.get(sid)
    if want:
        doc = store.list("strategies", filters={"id": sid}, limit=1)[0]
        cur = doc.get("status")
        if want == "RETIRED" and cur != "DISABLED":
            store.update("strategies", sid, {"status": "DISABLED"})
            store.create("version_events", {
                "strategy_id": sid, "kind": "LIFECYCLE",
                "detail": f"{cur} -> DISABLED (lifecycle RETIRED, registry)",
                "at": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc).isoformat()})
        elif want == "LIVE" and cur == "DISABLED":
            store.update("strategies", sid, {"status": "ACTIVE"})
            store.create("version_events", {
                "strategy_id": sid, "kind": "LIFECYCLE",
                "detail": "DISABLED -> ACTIVE (lifecycle LIVE, registry)",
                "at": __import__("datetime").datetime.now(
                    __import__("datetime").timezone.utc).isoformat()})


def active_params(strategy_id: str) -> Dict[str, Any]:
    store = get_store()
    active = store.list("strategy_versions",
                        filters={"strategy_id": strategy_id, "active": True}, limit=1)
    if active:
        return dict(active[0]["params"])
    return dict(get_strategy(strategy_id).base_params)


def active_version(strategy_id: str) -> str:
    store = get_store()
    active = store.list("strategy_versions",
                        filters={"strategy_id": strategy_id, "active": True}, limit=1)
    return active[0]["version"] if active else get_strategy(strategy_id).version


def approve_hypothesis(user_id: str, hypothesis_id: str) -> Dict[str, Any]:
    """USER APPROVAL -> new strategy version (SPEC §26)."""
    store = get_store()
    hyp = store.get("hypotheses", hypothesis_id)
    if not hyp:
        raise ValueError("Hypothesis not found")
    if hyp.get("user_decision"):
        raise ValueError(f"Hypothesis already decided ({hyp['user_decision']})")
    strategy_id = hyp["strategy_id"]

    current_version = active_version(strategy_id)
    new_version = _bump(current_version)
    params = active_params(strategy_id)
    old_value = params.get(hyp["variable"])
    params[hyp["variable"]] = hyp["new_value"]

    version_doc = store.create("strategy_versions", {
        "strategy_id": strategy_id,
        "version": new_version,
        "params": params,
        "changes": [{"variable": hyp["variable"],
                     "old_value": old_value,
                     "new_value": hyp["new_value"]}],
        "hypothesis_id": hypothesis_id,
        "experiment_id": hyp.get("experiment_id"),
        "active": True,
        "note": f"{hyp['variable']}: {old_value} -> {hyp['new_value']} "
                f"(approved {hyp['hypothesis_id']})",
    })
    # deactivate previous versions of this strategy
    for v in store.list("strategy_versions", filters={"strategy_id": strategy_id}):
        if v["id"] != version_doc["id"]:
            store.update("strategy_versions", v["id"], {"active": False})
    store.update("strategies", strategy_id, {
        "active_version": new_version,
        "status": store.get("strategies", strategy_id).get("status", "ACTIVE"),
    })
    store.update("hypotheses", hypothesis_id, {
        "status": "APPROVED", "user_decision": "APPROVED",
        "applied_version": new_version,
    })
    return store.get("strategy_versions", version_doc["id"])


def set_param_direct(user_id: str, strategy_id: str, variable: str,
                     value: Any) -> Dict[str, Any]:
    """USER-initiated parameter change from the Strategy Manager UI.

    Human-set = human-approved (SPEC: the AI can never apply a strategy
    change automatically). Same immutability contract as hypothesis
    approval: a NEW active version is created, the previous ones retained
    and rollback-able, and the change is audited (P17)."""
    from ..core.permissions import audit
    strat = get_strategy(strategy_id)
    spec = (getattr(strat, "experiment_variables", {}) or {}).get(variable)
    if spec is None:
        raise KeyError(f"unknown variable '{variable}'")
    kind = spec.get("type")
    if kind == "select":
        opts = list(spec.get("options") or [])
        if value not in opts:
            raise ValueError(f"{variable} must be one of {opts}")
    else:
        try:
            value = int(value) if kind == "int" else float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{variable} must be a number")
        if "min" in spec and value < spec["min"]:
            raise ValueError(f"{variable} below minimum {spec['min']}")
        if "max" in spec and value > spec["max"]:
            raise ValueError(f"{variable} above maximum {spec['max']}")
    store = get_store()
    params = active_params(strategy_id)
    old_value = params.get(variable)
    if old_value == value:
        raise ValueError(f"{variable} is already {value}")
    params[variable] = value
    new_version = _bump(active_version(strategy_id))
    doc = store.create("strategy_versions", {
        "strategy_id": strategy_id,
        "version": new_version,
        "params": params,
        "changes": [{"variable": variable,
                     "old_value": old_value,
                     "new_value": value}],
        "hypothesis_id": None,
        "experiment_id": None,
        "active": True,
        "note": f"{variable}: {old_value} -> {value} (user setting)",
    })
    for v in store.list("strategy_versions", filters={"strategy_id": strategy_id}):
        if v["id"] != doc["id"]:
            store.update("strategy_versions", v["id"], {"active": False})
    sdoc = store.get("strategies", strategy_id)
    store.update("strategies", strategy_id, {
        "active_version": new_version,
        "status": (sdoc or {}).get("status", "ACTIVE"),
    })
    audit(user_id, "strategy.param.set", None,
          {"strategy_id": strategy_id, variable: old_value},
          {"strategy_id": strategy_id, variable: value},
          f"user set {variable} on {strategy_id}")
    return doc


def reject_hypothesis(user_id: str, hypothesis_id: str) -> Dict[str, Any]:
    """REJECT: change NOT applied; hypothesis retained (SPEC §26)."""
    store = get_store()
    hyp = store.get("hypotheses", hypothesis_id)
    if not hyp:
        raise ValueError("Hypothesis not found")
    if hyp.get("user_decision"):
        raise ValueError(f"Hypothesis already decided ({hyp['user_decision']})")
    store.update("hypotheses", hypothesis_id, {
        "status": "REJECTED", "user_decision": "REJECTED",
    })
    return store.get("hypotheses", hypothesis_id)


def rollback(strategy_id: str, target_version: Optional[str] = None) -> Dict[str, Any]:
    """Roll back to a previous version; history is never destroyed (SPEC §53)."""
    store = get_store()
    versions = store.list("strategy_versions", filters={"strategy_id": strategy_id})
    if target_version is None:
        sorted_vs = sorted(versions, key=lambda v: (v["version"]))
        actives = [v for v in sorted_vs if v.get("active")]
        idx = sorted_vs.index(actives[-1]) if actives else len(sorted_vs) - 1
        if idx <= 0:
            raise ValueError("Already at the original version - nothing to roll back to.")
        target = sorted_vs[idx - 1]
    else:
        matches = [v for v in versions if v["version"] == target_version]
        if not matches:
            raise ValueError(f"Version {target_version} not found")
        target = matches[0]
    for v in versions:
        store.update("strategy_versions", v["id"], {"active": v["id"] == target["id"]})
    store.update("strategies", strategy_id, {"active_version": target["version"]})
    store.create("agent_activity", {
        "userId": None, "kind": "STRATEGY_VERSION_UPDATED",
        "message": f"{strategy_id} rolled back to v{target['version']} "
                   "(previous versions retained)",
    })
    return target


def compare_versions(strategy_id: str, version_a: str, version_b: str,
                     backtester) -> Dict[str, Any]:
    """SPEC §52: compare two versions on the SAME current dataset."""
    store = get_store()
    va = [v for v in store.list("strategy_versions", filters={"strategy_id": strategy_id})
          if v["version"] == version_a]
    vb = [v for v in store.list("strategy_versions", filters={"strategy_id": strategy_id})
          if v["version"] == version_b]
    if not va or not vb:
        raise ValueError("Version not found")
    market, timeframe = "XAUUSD", "15M"
    ra = backtester.run(None, strategy_id, market, timeframe, params=va[0]["params"], save=False)
    rb = backtester.run(None, strategy_id, market, timeframe, params=vb[0]["params"], save=False)
    from ..learning.metrics import compute_metrics
    diffs = []
    pa, pb = va[0]["params"], vb[0]["params"]
    for k in pa:
        if pa[k] != pb.get(k):
            diffs.append({"variable": k, "old": pa[k], "new": pb.get(k)})
    return {
        "strategy_id": strategy_id,
        "a": {"version": version_a, "params": va[0]["params"],
              "metrics": compute_metrics(ra.get("trades", []))},
        "b": {"version": version_b, "params": vb[0]["params"],
              "metrics": compute_metrics(rb.get("trades", []))},
        "changed": diffs,
        "dataset": ra.get("dataset"),
    }
