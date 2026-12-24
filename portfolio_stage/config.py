from __future__ import annotations

import copy
import os

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULTS = {
    "benchmark": "SPY",
    "paths": {"trades": "portfolio/trades.csv", "meta": "portfolio/meta.csv", "output": "output",
              "cache": "cache", "slips": "slips", "cash": "portfolio/cash.csv", "gold": "portfolio/gold.csv",
              "cost_basis": "portfolio/cost_basis.csv",
              "history": "portfolio/history.csv"},
    "groups": ["semi", "tech", "cyber", "power", "space", "health", "fin", "def"],
    "qualities": ["A", "B", "C", "EC", "ET"],
    "etf_qualities": ["EC", "ET"],
    "stage": {"sma_weeks": 30, "sma_short_weeks": 10, "slope_lookback_weeks": 4, "slope_t": 1.0,
              "confirm_weeks": 2, "min_sma_weeks": 10, "warn_stage_days": 100, "warn_slope_down_weeks": 3},
    "rs": {"mansfield_weeks": 52, "mansfield_min_weeks": 26, "ret_3m_days": 63, "ret_6m_days": 126},
    "minervini": {"low_mult": 1.30, "high_mult": 0.75, "sma200_trend_days": 22},
    "levels": {"swing_lookback_days": 120, "pivot_bars": 5, "atr_period": 14, "rsi_period": 14,
               "stop_atr_mult": 1.0, "new_high_target_atr_mult": 3.0, "near_atr_mult": 0.25,
               "recent_low_days": 20, "max_stop_atr_mult": 3.0, "zone_atr_mult": 0.25,
               "weekly": {"pivot_weeks": 5, "lookback_weeks": 156, "zone_atr_mult": 0.25, "near_atr_mult": 0.25,
                          "min_room_r": 1.0}},
    "rdcf": {"enabled": True, "discount_rate_pct": {"A": 9.0, "B": 10.0, "C": 11.0}, "default_rate_pct": 10.0,
             "terminal_growth_pct": 3.0, "years": 10, "fallback_fcf_margin_pct": 15.0, "require_sbc": True,
             "verdict_gap_pts": 5.0},
    "sizing": {"enabled": True, "method": "target_weight", "tranche": {"star": 0.5, "normal": 1 / 3, "small": 1 / 6},
               "min_usd": 20, "risk_pct": 0.25, "low_room_mult": 0.5, "default_cap_pct": 5.0,
               "tier_cap_pct": {"A": 8.0, "B": 5.0, "C": 3.0}, "earnings_days": 5, "earnings_mult": 0.5,
               "group_cap_pct": {"semi": 26, "tech": 18, "cyber": 7, "power": 8, "space": 6, "health": 15,
                                 "fin": 10, "def": 10}},
    "take_profit": {"extended_pct_above_sma10w": 25, "rsi_w_max": 80, "extended_trim": 0.25, "below_sma30w_weeks": 2},
    "alerts": {"gap_pct": 5.0, "max_weight_pct": 5.0, "max_quality_c_pct": 7.0, "earnings_days": 5},
    "data": {"history_period": "5y", "retries": 3, "backoff_seconds": 2, "fundamentals_refresh_days": 7,
             "stale_days": 5, "stale_retries": 3, "stale_wait_seconds": 120},
    "ingest": {"model": "claude-sonnet-5-5", "slip_timezone": "Asia/Bangkok", "amount_tolerance_pct": 1.0,
               "check_price_vs_day_range": True, "day_range_tolerance_pct": 2.0},
    "reconcile": {"tolerance_pct": 2.0},
    "telegram": {"silent": False, "send_when_no_alerts": True, "focus": True, "momentum": False},
    "quality_scores": {"growth_pct": [0, 5, 10, 20, 40], "net_margin_pct": [-10, 0, 5, 15, 25],
                       "debt_to_equity": [25, 50, 100, 150, 250], "pe": [15, 20, 30, 45, 70],
                       "ev_to_sales": [2, 4, 8, 15, 30],
                       "net_debt_ebitda": [0.5, 1, 2, 3, 4],
                       "debt": {"high_x": 4, "rising_x": 1.0, "core_max_x": 3},
                       "growth_capex": {"min_capex_pct_rev": 15, "min_capex_growth_pct": 30, "min_rev_growth_pct": 10,
                                        "min_ocf_sbc_margin_pct": 15, "review_after_quarters": 8},
                       "consistency": {"quarter_equivalents": 12, "min_units": 6, "cyclical_drop_pct": 10},
                       "cyclical": {"drop_pct": 10, "consec_quarters": 3, "deep_drop_pct": 30, "window_quarters": 20,
                                    "min_quarters": 12, "industries": []},
                       "lender": {"sectors": ["Financial Services"], "industry_words": ["bank", "mortgage"],
                                  "industry_words_if_no_ebitda": ["credit services"]},
                       "trend_pts": 5, "dilution_pct": 3,
                       "fin_history": {"enabled": True, "max_diff_pct": 3, "stale_days": 14},
                       "tier_suggest": {"a_min_pct": 80, "a_min_cash_margin_pct": 10, "b_min_pct": 60,
                                        "b_min_rev_growth_pct": 20}},
    "rs_score": {"windows_days": [63, 126, 189, 252], "weights": [0.4, 0.2, 0.2, 0.2]},
    "ohlc": {"days": 500},
    "valuation": {"min_analysts": 3,
                  "labels": [["Bargain", 30], ["Undervalued", 10], ["Fair", -10], ["Overvalued", -25],
                             ["Premium", None]]},
    "portfolio": {"fx_ticker": "THB=X", "backcast_days": 756},
    "books": {"trade": {"trades": "portfolio/trade_book/trades.csv", "meta": "portfolio/trade_book/meta.csv"}},
    "extended": {"max_atr_above_ema21": 2.0, "max_pct_above_sma10w": 10.0},
    "entry": {"mode": "daily", "no_chase": True, "max_atr_above_zone": 0.5, "max_atr_above_ema21": 1.0, "min_room_r_daily": 0.5,
              "sell_crash_atr_below_ema21": 1.5, "max_sell_atr_above": 2.0, "track_days": 20, "wait_weeks": 6},
    "macd_w": {"enabled": True, "fast": 12, "slow": 26, "signal": 9, "min_weeks": 35},
    "insider": {"enabled": True, "window_days": 30, "cluster_buyers": 2, "exec_buy_usd": 100_000, "sell_cluster_sellers": 3},
    "accumulate": {"min_weeks": 60, "oversold_rsi": 30, "oversold_lookback_weeks": 26, "low_lookback_weeks": 52,
                   "min_base_weeks": 6, "max_base_width_pct": 35, "near_ema_pct": 5, "min_drawdown_pct": 25,
                   "ema_counts_as_exhausted": True, "breakout_hold_pct": 5},
    "sectors": {"enabled": True, "ratio_weeks": 10, "momentum_weeks": 4, "tail_weeks": 52,
                "etfs": {"XLK": "Technology", "XLV": "Health Care", "XLF": "Financials", "XLE": "Energy",
                         "XLI": "Industrials", "XLY": "Consumer Discretionary", "XLP": "Consumer Staples",
                         "XLU": "Utilities", "XLB": "Materials", "XLRE": "Real Estate",
                         "XLC": "Communication Services", "SMH": "Semiconductors"},
                "semis_etf": "SMH", "semis_industry_keywords": ["semiconductor"],
                "yahoo_sector_to_etf": {"Technology": "XLK", "Healthcare": "XLV", "Financial Services": "XLF",
                                        "Energy": "XLE", "Industrials": "XLI", "Consumer Cyclical": "XLY",
                                        "Consumer Defensive": "XLP", "Utilities": "XLU", "Basic Materials": "XLB",
                                        "Real Estate": "XLRE", "Communication Services": "XLC"}},
    "rates": {"enabled": True, "levels": [[5.25, "เฝ้าระวัง"], [5.5, "สูง"]], "jump_5d_bp": 20, "jump_21d_bp": 40},
    "credit": {"enabled": True, "widen_21d_bp": {"HY": 50, "BB": 40, "BBB": 25},
               "from_low_bp": {"HY": 100, "BB": 75, "BBB": 40}, "gap_widen_21d_bp": 150,
               "levels": [[500, "เตือน"], [700, "วิกฤต"]], "spy_near_high_pct": 5.0, "divergence_from_low_bp": 75},
    "universe": {"enabled": True, "min_price": 3.0, "min_dollar_volume": 5_000_000, "history_period": "1y",
                 "download_batch": 250},
    "momentum": {"min_ret_pct": 30.0, "max_rank_top_pct": 10, "min_adv20_usd": 20_000_000, "min_price": 5.0,
                 "require_setup": True, "telegram_rows": 40},
    "validator": {"script": "tools/validate_output.py", "holdings_csv": "holdings.csv", "timeout_seconds": 300},
    "events": {"earnings_ahead_days": 7, "news_lookback_days": 7, "max_news_per_ticker": 2, "move_pct": 5.0,
               "include_etfs": False,
               "big_news_keywords": ["earnings", "results", "guidance", "outlook", "FDA", "acquir", "merger",
                                     "offering", "lawsuit", "downgrad", "upgrad", "CEO", "contract", "buyback"],
               "exclude_keywords": ["stocks? to (buy|watch|own)", "should you (buy|sell)"],
               "exclude_questions": True},
    "estimates": {"enabled": True, "beat_quarters": 4, "up_pct": 2.0, "down_pct": 2.0, "sharp_cut_pct": 5.0},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: str | None = None) -> dict:
    path = path or os.path.join(ROOT, "config.yaml")
    try:
        with open(path, encoding="utf-8") as f:
            user = yaml.safe_load(f) or {}
    except FileNotFoundError:
        user = {}
    cfg = _merge(DEFAULTS, user)
    cfg["paths"] = {k: v if os.path.isabs(v) else os.path.join(ROOT, v) for k, v in cfg["paths"].items()}
    return cfg


def load_dotenv(path: str | None = None) -> None:
    """KEY=VALUE lines from .env in the repo root (real environment variables win)."""
    path = path or os.path.join(ROOT, ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and v and not os.environ.get(k):
                os.environ[k] = v
