"""
Lightweight Launch Self-Check for ForexMind AI (Integration-Only: NO backtests, NO test trades).

Run automatically at backend boot before enabling order routing. Validates:
  1. account_profiles.yaml structure, LILFISH and every prop account's firm profile
  2. All configured strategy IDs are registered in STRATEGY_CLASSES
  3. Broker symbol mapping & contract specs (blocks QQQ/proxy for US100; checks tick_size/value/lot_min)
  4. Live data feed presence, UTC timezone, bar count >= min_bars, and recency
  5. State persistence directory is writable (for trade_manager.py & PropPhaseState)
  6. IANA timezone support for UTC and America/New_York
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

from risk.lot_sizing import SymbolSpec
from risk.firm_rules import get_firm_rules
from risk.risk_engine_prop import PropPhaseState, config_from_account_profile
from risk.risk_engine_lilfish import LilfishPersistedState, lilfish_config_from_account_profile

log = logging.getLogger("forexmind.startup_self_check")

FORBIDDEN_US100_PROXIES = frozenset({"QQQ", "TQQQ", "SQQQ", "NDX_ETF"})


@dataclass
class CheckItem:
    name: str
    ok: bool
    detail: str
    severity: str = "ERROR"   # "ERROR" | "WARN"


@dataclass
class SelfCheckReport:
    ok: bool
    checks: List[CheckItem] = field(default_factory=list)

    @property
    def errors(self) -> List[CheckItem]:
        return [c for c in self.checks if not c.ok and c.severity == "ERROR"]

    @property
    def warnings(self) -> List[CheckItem]:
        return [c for c in self.checks if not c.ok and c.severity == "WARN"]


def run_startup_self_check(
    profiles_config: Dict[str, Any],
    registered_strategy_ids: Iterable[str],
    symbol_specs: Dict[str, SymbolSpec],
    state_dir: str | Path,
    feed_bar_counts: Optional[Dict[str, int]] = None,
    min_bars_by_feed: Optional[Dict[str, int]] = None,
    feed_last_bar_utc: Optional[Dict[str, datetime]] = None,
    now_utc: Optional[datetime] = None,
) -> SelfCheckReport:
    checks: List[CheckItem] = []
    reg_set = set(registered_strategy_ids)
    now = now_utc or datetime.now(timezone.utc)

    # 1. Timezone DB check
    for tz_name in ("UTC", "America/New_York"):
        try:
            ZoneInfo(tz_name)
            checks.append(CheckItem(f"tz:{tz_name}", True, "IANA tz available"))
        except Exception as exc:
            checks.append(CheckItem(f"tz:{tz_name}", False, f"missing tzdata: {exc}"))

    # 2. Profiles config check: LILFISH plus any number of named prop accounts.
    accounts = profiles_config.get("accounts", {})
    if "LILFISH" not in accounts:
        checks.append(CheckItem("profile:LILFISH", False, "missing account profile 'LILFISH'"))
    prop_accounts = [
        n for n, a in accounts.items()
        if n != "LILFISH" and (a.get("risk_engine") == "PropPassRiskEngine" or "firm" in a or n.startswith("PROP_PASS"))
    ]
    if not any(accounts[n].get("enabled", True) for n in prop_accounts):
        checks.append(CheckItem("profile:PROP_PASS", False, "no enabled prop challenge account profile"))

    seen_state_files: Dict[str, str] = {}
    for name, acct in accounts.items():
        if name != "LILFISH" and name not in prop_accounts:
            checks.append(CheckItem(f"profile:{name}", False, f"unrecognised account profile '{name}'"))
            continue

        sids = list(acct.get("strategy_ids", []))
        sids += [x for x in acct.get("challenge_strategy_ids", []) if x not in sids]
        sids += [x for x in acct.get("funded_strategy_ids", []) if x not in sids]
        missing = [x for x in sids if x not in reg_set]
        if missing:
            checks.append(CheckItem(f"strategies:{name}", False, f"unregistered strategy_ids: {missing}"))
        elif not sids:
            checks.append(CheckItem(f"strategies:{name}", False, "no strategy_ids configured"))
        else:
            checks.append(CheckItem(f"strategies:{name}", True, f"{len(sids)} strategies registered"))

        if name in prop_accounts:
            try:
                if acct.get("risk_engine") != "PropPassRiskEngine":
                    raise ValueError("prop account must use risk_engine: PropPassRiskEngine")
                cfg = config_from_account_profile(name, acct)
                ZoneInfo(cfg.daily_reset_tz)
                if acct.get("initial_stage", "phase1") not in ("phase1", "phase2", "funded"):
                    raise ValueError(f"invalid initial_stage {acct.get('initial_stage')!r}")
                if not acct.get("funded_strategy_ids"):
                    raise ValueError("missing funded_strategy_ids")
                state_file = acct.get("phase_state_file")
                if state_file and Path(state_file).exists():
                    saved = PropPhaseState.load(state_file)
                    saved_firm = saved.firm or "blue_guardian"
                    if saved_firm != cfg.firm:
                        raise ValueError(
                            f"saved state {state_file} belongs to '{saved_firm}', configured firm is '{cfg.firm}'"
                        )
                if get_firm_rules(cfg.firm).drawdown_type == "trailing_eod":
                    from risk.risk_engine_prop import PropPassRiskEngine
                    probe = PropPassRiskEngine(cfg)
                    if not probe.funded_lilfish.trailing:
                        raise ValueError("funded Aqua account must use the trailing floor and cushion sizing")
                floor = cfg.starting_balance - cfg.static_max_loss_usd
                checks.append(CheckItem(
                    f"firm:{name}", True,
                    f"{get_firm_rules(cfg.firm).display_name}; enabled={acct.get('enabled', True)}; "
                    f"targets +{cfg.phase1_target_usd:g}/+{cfg.phase2_target_usd:g}; "
                    f"daily loss {cfg.broker_daily_loss_usd:g}; initial floor {floor:g}; "
                    f"reset {cfg.daily_reset_hour:02d}:{cfg.daily_reset_minute:02d} {cfg.daily_reset_tz}",
                ))
            except Exception as exc:
                checks.append(CheckItem(f"firm:{name}", False, str(exc)))
        elif acct.get("risk_engine", "LilfishRiskEngine") != "LilfishRiskEngine":
            checks.append(CheckItem(f"profile:{name}", False, "LILFISH must use LilfishRiskEngine"))
        else:
            try:
                lcfg = lilfish_config_from_account_profile(name, acct)
                lpath = acct.get("risk_state_file")
                if lcfg.drawdown_type != "trailing_eod" or lcfg.floor_flatten_buffer_usd != 10.0:
                    raise ValueError("LILFISH requires trailing_eod and a $10 floor flatten buffer")
                if (lcfg.daily_stop_usd != -150.0 or lcfg.floating_block_usd != 90.0
                        or lcfg.floating_flatten_usd != 95.0 or lcfg.open_risk_cap_usd > 90.0):
                    raise ValueError("LILFISH requires -$150 daily stop, $90 open-risk/block and $95 floating flatten")
                if not lpath:
                    raise ValueError("LILFISH requires risk_state_file for the persistent trailing floor")
                described = ""
                if Path(lpath).exists():
                    saved_l = LilfishPersistedState.load(lpath)
                    if saved_l.account_name != lcfg.account_name:
                        raise ValueError(f"saved risk state {lpath} belongs to '{saved_l.account_name}'")
                    saved_floor = float(saved_l.trailing_floor_usd)
                    if saved_floor < lcfg.static_floor_usd:
                        raise ValueError("saved LILFISH trailing floor is below the initial floor")
                    active_floor = max(saved_floor, lcfg.current_floor_usd or saved_floor)
                    described = f"saved trailing floor {active_floor:g}"
                    if lcfg.current_floor_usd is not None and lcfg.current_floor_usd < saved_floor and (
                        saved_l.applied_seed_usd != lcfg.current_floor_usd
                    ):
                        checks.append(CheckItem(
                            f"floor_seed:{name}", False,
                            f"current_floor_usd {lcfg.current_floor_usd:g} is below saved floor {saved_floor:g}; "
                            "the saved floor is retained",
                            severity="WARN",
                        ))
                elif lcfg.current_floor_usd is not None:
                    described = f"initial trailing floor {lcfg.current_floor_usd:g} from dashboard seed"
                else:
                    described = "trailing floor will initialize at first broker update"
                    checks.append(CheckItem(
                        f"floor_seed:{name}", False,
                        "current_floor_usd is null; enter the current floor from the Aqua dashboard before first launch. "
                        "Otherwise the first broker update will set max(4500, max(balance, equity) - 500)",
                        severity="WARN",
                    ))
                checks.append(CheckItem(
                    f"firm:{name}", True,
                    f"Aqua 2 Step Pro funded; {described}; reset 00:00 UTC; "
                    f"cushion sizing {lcfg.tier_low_risk_usd:g}/{lcfg.tier_mid_risk_usd:g}/{lcfg.tier_high_risk_usd:g}",
                ))
            except Exception as exc:
                checks.append(CheckItem(f"firm:{name}", False, str(exc)))

        if acct.get("execution_mode", "record_only") not in ("live", "record_only"):
            checks.append(CheckItem(f"mode:{name}", False, f"invalid execution_mode {acct.get('execution_mode')!r}"))

        if acct.get("enabled", True):
            for key in ("phase_state_file", "risk_state_file", "trade_manager_state_file"):
                f = acct.get(key)
                if (key == "risk_state_file" and name != "LILFISH") or (key == "phase_state_file" and name == "LILFISH"):
                    if not f:
                        continue
                if not f:
                    # Minimal configs used by older integrations may omit state paths.
                    if "firm" in acct:
                        checks.append(CheckItem(f"state:{name}:{key}", False, f"missing {key}"))
                    continue
                if f in seen_state_files:
                    checks.append(CheckItem(
                        f"state:{name}:{key}", False,
                        f"state file {f} is also used by {seen_state_files[f]}",
                    ))
                else:
                    seen_state_files[f] = name

    # 3. Broker symbol mapping & contract specs (explicitly reject QQQ proxy for US100)
    required_syms = ("US100", "XAUUSD", "USDJPY", "BTCUSD", "EURUSD")
    for sym in required_syms:
        spec = symbol_specs.get(sym)
        if spec is None:
            checks.append(CheckItem(f"spec:{sym}", False, f"missing broker SymbolSpec for {sym}"))
            continue
        if sym == "US100" and spec.broker_symbol.upper() in FORBIDDEN_US100_PROXIES:
            checks.append(
                CheckItem(
                    "spec:US100_no_proxy",
                    False,
                    f"US100 mapped to forbidden proxy '{spec.broker_symbol}' — must use broker cash CFD (e.g. NAS100/USTEC)",
                )
            )
            continue
        valid = (
            spec.tick_size > 0
            and spec.tick_value > 0
            and spec.contract_size > 0
            and spec.lot_min > 0
            and spec.lot_step > 0
        )
        checks.append(
            CheckItem(
                f"spec:{sym}",
                valid,
                f"broker={spec.broker_symbol} tick={spec.tick_size}/{spec.tick_value} "
                f"contract={spec.contract_size} min_lot={spec.lot_min} stops={spec.stops_level_px}",
            )
        )

    # 4. Data feed presence & bar counts (optional dict keyed by "SYMBOL:TF", e.g. "US100:5M")
    if feed_bar_counts is not None:
        req_bars = min_bars_by_feed or {}
        for key, cnt in feed_bar_counts.items():
            need = req_bars.get(key, 1)
            ok = cnt >= need
            checks.append(CheckItem(f"feed_bars:{key}", ok, f"bars={cnt} (min={need})"))
    if feed_last_bar_utc is not None:
        for key, ts in feed_last_bar_utc.items():
            if ts.tzinfo is None:
                checks.append(CheckItem(f"feed_tz:{key}", False, "bar timestamp is naive (must be UTC)"))
            else:
                age_h = (now - ts.astimezone(timezone.utc)).total_seconds() / 3600.0
                # Allow up to 72h for weekend gaps
                checks.append(
                    CheckItem(
                        f"feed_fresh:{key}",
                        age_h <= 72.0,
                        f"last_bar_age={age_h:.1f}h",
                        severity="WARN" if age_h <= 120.0 else "ERROR",
                    )
                )

    # 5. State directory writable
    try:
        sd = Path(state_dir)
        sd.mkdir(parents=True, exist_ok=True)
        probe = sd / ".startup_write_probe"
        probe.write_text("ok")
        probe.unlink()
        checks.append(CheckItem("state_dir_writable", True, f"writable: {sd}"))
    except Exception as exc:
        checks.append(CheckItem("state_dir_writable", False, f"not writable ({state_dir}): {exc}"))

    overall_ok = all(c.ok or c.severity != "ERROR" for c in checks)
    for c in checks:
        lvl = logging.INFO if c.ok else (logging.WARNING if c.severity == "WARN" else logging.ERROR)
        log.log(lvl, "[STARTUP_CHECK] %s | %s | %s", "PASS" if c.ok else c.severity, c.name, c.detail)
    return SelfCheckReport(ok=overall_ok, checks=checks)
