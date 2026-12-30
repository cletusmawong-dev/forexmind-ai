# Merge into backend/app/risk/strategy_rules.py.
# Spread caps are in instrument price units. scan_bars = completed history to feed.
# If the engine's rule-row schema is fixed, map these fields to its existing fields
# and read the portfolio constants from the central risk engine.

STRATEGY_RULES_NEW = {'strategy_r16_gold_choch_30m': {'markets': ['XAUUSD'],
                                 'timeframe': '30M',
                                 'session_window_utc': ('07:00', '17:30'),
                                 'max_spread_usd': 0.5,
                                 'scan_bars': 20000,
                                 'risk_usd': 30,
                                 'notes': 'limit order, 3 h validity; partials 1/3-1/3-1/3; BE after TP1; 48 '
                                          'h / Fri 20:00 UTC exit',
                                 'strategy_group': 'combined',
                                 'risk_usd_by_market': {'XAUUSD': 30.0},
                                 'reduced_risk_usd_by_market': {'XAUUSD': 30.0},
                                 'server_timezone_convert_to': 'UTC'},
 'strategy_r15_noise_us100': {'markets': ['US100'],
                              'timeframe': '1M',
                              'session_window_et': ('10:00', '15:01'),
                              'max_spread_usd': 3.0,
                              'scan_bars': 45000,
                              'risk_usd': 30,
                              'notes': 'no TP; trade manager must flatten at 15:55 America/New_York; max 1 '
                                       'trade/day',
                              'strategy_group': 'combined',
                              'risk_usd_by_market': {'US100': 30.0},
                              'reduced_risk_usd_by_market': {'US100': 30.0},
                              'server_timezone_convert_to': 'UTC'},
 'strategy_r15_noise_btcusd': {'markets': ['BTCUSD'],
                               'timeframe': '1M',
                               'session_window_et': ('10:00', '15:01'),
                               'max_spread_usd': 100.0,
                               'scan_bars': 45000,
                               'risk_usd': 30,
                               'notes': 'no TP; trade manager must flatten at 15:55 America/New_York; max 1 '
                                        'trade/day',
                               'strategy_group': 'combined',
                               'risk_usd_by_market': {'BTCUSD': 30.0},
                               'reduced_risk_usd_by_market': {'BTCUSD': 30.0},
                               'server_timezone_convert_to': 'UTC'},
 'strategy_r3_tsmom_h1_limit_v2': {'markets': ['XAUUSD', 'US100', 'BTCUSD'],
                                   'timeframe': '1H',
                                   'session_window_utc': None,
                                   'max_spread_usd': {'XAUUSD': 0.5, 'US100': 3.0, 'BTCUSD': 100.0},
                                   'scan_bars': 6000,
                                   'risk_usd': 30,
                                   'notes': 'limit 0.75 ATR pullback, cancel after 6 h; 50% at 1R then BE; '
                                            'TP 3R; 96 h / Fri 20:00 UTC exit',
                                   'strategy_group': 'r3_v2',
                                   'risk_usd_by_market': {'XAUUSD': 30.0, 'US100': 30.0, 'BTCUSD': 30.0},
                                   'reduced_risk_usd_by_market': {'XAUUSD': 7.5, 'US100': 7.5, 'BTCUSD': 7.5},
                                   'server_timezone_convert_to': 'UTC'},
 'strategy_r3_rsi2_daily_v2': {'markets': ['XAUUSD', 'US100', 'BTCUSD'],
                               'timeframe': '1D',
                               'session_window_utc': None,
                               'max_spread_usd': {'XAUUSD': 0.5, 'US100': 3.0, 'BTCUSD': 100.0},
                               'scan_bars': 600,
                               'risk_usd': 30,
                               'notes': 'market at next daily open; exit on D1 close > SMA5 or after 10 '
                                        'trading days; no TP',
                               'strategy_group': 'r3_v2',
                               'risk_usd_by_market': {'XAUUSD': 30.0, 'US100': 30.0, 'BTCUSD': 30.0},
                               'reduced_risk_usd_by_market': {'XAUUSD': 7.5, 'US100': 7.5, 'BTCUSD': 7.5},
                               'server_timezone_convert_to': 'UTC'},
 'strategy_dark_venus_fixed_h1_v2': {'markets': ['XAUUSD', 'US100', 'BTCUSD'],
                                     'timeframe': '1H',
                                     'session_window_utc': ('00:00', '21:00'),
                                     'friday_last_entry_utc': '18:00',
                                     'max_spread_usd': {'XAUUSD': 0.5, 'US100': 3.0, 'BTCUSD': 100.0},
                                     'scan_bars': 4000,
                                     'risk_usd': 30,
                                     'notes': '16 h max hold; Fri 20:00 UTC close; max 2 open across '
                                              'markets; -3R daily realized cap',
                                     'strategy_group': 'dark_venus_v2',
                                     'risk_usd_by_market': {'XAUUSD': 30.0, 'US100': 30.0, 'BTCUSD': 30.0},
                                     'reduced_risk_usd_by_market': {'XAUUSD': 7.5,
                                                                    'US100': 7.5,
                                                                    'BTCUSD': 7.5},
                                     'server_timezone_convert_to': 'UTC',
                                     'days_utc': [0, 1, 2, 3, 4]}}


PORTFOLIO_RULES = {
    "max_open_trades": 2,                 # open positions + pending entry orders
    "max_open_risk_usd": 60.0,            # sum of initial risk
    "max_per_symbol": 1,                  # includes pending orders; same or opposite direction
    "max_open_by_group": {"combined": 2, "r3_v2": 2, "dark_venus_v2": 2},
    "daily_stop_usd": -60.0,              # UTC day, realized net P/L; stop new entries
    "floating_loss_limit_usd": 100.0,
    "broker_daily_loss_usd": 250.0,
    "static_min_equity_usd": 4500.0,
    "dark_venus_daily_stop_r": -3.0,
    "simultaneous_priority": ["combined", "r3_v2", "dark_venus_v2"],
}
