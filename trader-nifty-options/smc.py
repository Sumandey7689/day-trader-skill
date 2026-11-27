#!/usr/bin/env python3
"""Smart Money Concepts (SMC) detector for NIFTY 50 intraday charts.

Detects:
  - Swing Highs / Swing Lows (fractal pivots)
  - BOS (Break of Structure) & CHOCH (Change of Character)
  - Order Blocks (OB) - unmitigated bullish & bearish institutional zones
  - Fair Value Gaps (FVG) - 3-candle imbalances & active/filled status
  - Liquidity Sweeps - stop-hunts beyond prior swings / PDH / PDL
"""


def find_swings(bars, left=2, right=2):
    """Identify confirmed swing highs and swing lows without lookahead bias."""
    highs = []
    lows = []
    n = len(bars)
    for i in range(left, n - right):
        h = bars[i]["high"]
        l = bars[i]["low"]
        is_sh = all(bars[j]["high"] <= h for j in range(i - left, i)) and all(
            bars[j]["high"] < h for j in range(i + 1, i + right + 1)
        )
        is_sl = all(bars[j]["low"] >= l for j in range(i - left, i)) and all(
            bars[j]["low"] > l for j in range(i + 1, i + right + 1)
        )
        if is_sh:
            highs.append({"index": i, "price": round(h, 2), "time": bars[i]["ist_str"]})
        if is_sl:
            lows.append({"index": i, "price": round(l, 2), "time": bars[i]["ist_str"]})
    return highs, lows


def detect_structure(bars, left=2, right=2):
    """Detect market trend, BOS, and CHOCH events sequentially."""
    swing_highs, swing_lows = find_swings(bars, left=left, right=right)
    events = []
    trend = "NEUTRAL"
    last_sh = None
    last_sl = None
    sh_ptr = 0
    sl_ptr = 0
    broken_sh_indices = set()
    broken_sl_indices = set()

    for i, bar in enumerate(bars):
        # Confirm pivots that matured by bar i (pivot index + right <= i)
        while sh_ptr < len(swing_highs) and swing_highs[sh_ptr]["index"] + right <= i:
            last_sh = swing_highs[sh_ptr]
            sh_ptr += 1
        while sl_ptr < len(swing_lows) and swing_lows[sl_ptr]["index"] + right <= i:
            last_sl = swing_lows[sl_ptr]
            sl_ptr += 1

        close = bar["close"]
        if last_sh and last_sh["index"] not in broken_sh_indices and close > last_sh["price"]:
            broken_sh_indices.add(last_sh["index"])
            kind = "CHOCH_BULLISH" if trend == "BEARISH" else "BOS_BULLISH"
            trend = "BULLISH"
            events.append({
                "type": kind,
                "direction": "BULLISH",
                "bar_index": i,
                "time": bar["ist_str"],
                "break_price": round(close, 2),
                "broken_level": last_sh["price"],
                "pivot_index": last_sh["index"],
            })
        elif last_sl and last_sl["index"] not in broken_sl_indices and close < last_sl["price"]:
            broken_sl_indices.add(last_sl["index"])
            kind = "CHOCH_BEARISH" if trend == "BULLISH" else "BOS_BEARISH"
            trend = "BEARISH"
            events.append({
                "type": kind,
                "direction": "BEARISH",
                "bar_index": i,
                "time": bar["ist_str"],
                "break_price": round(close, 2),
                "broken_level": last_sl["price"],
                "pivot_index": last_sl["index"],
            })

    return {
        "trend": trend,
        "swing_highs": swing_highs[-5:],
        "swing_lows": swing_lows[-5:],
        "events": events[-8:],
        "latest_event": events[-1] if events else None,
        "all_events": events,
    }


def detect_fvg(bars, min_gap_pts=3.0):
    """Detect 3-candle Fair Value Gaps (FVG) and track whether they remain unfilled."""
    fvgs = []
    n = len(bars)
    for i in range(2, n):
        b0 = bars[i - 2]
        b2 = bars[i]
        # Bullish FVG: bar[i].low > bar[i-2].high
        if b2["low"] - b0["high"] >= min_gap_pts:
            low_edge = round(b0["high"], 2)
            high_edge = round(b2["low"], 2)
            mitigated = any(bars[k]["low"] <= low_edge for k in range(i + 1, n))
            touched = any(bars[k]["low"] <= high_edge for k in range(i + 1, n))
            fvgs.append({
                "type": "BULLISH_FVG",
                "direction": "BULLISH",
                "bar_index": i,
                "time": b2["ist_str"],
                "low": low_edge,
                "high": high_edge,
                "mitigated": mitigated,
                "touched": touched,
            })
        # Bearish FVG: bar[i].high < bar[i-2].low
        elif b0["low"] - b2["high"] >= min_gap_pts:
            low_edge = round(b2["high"], 2)
            high_edge = round(b0["low"], 2)
            mitigated = any(bars[k]["high"] >= high_edge for k in range(i + 1, n))
            touched = any(bars[k]["high"] >= low_edge for k in range(i + 1, n))
            fvgs.append({
                "type": "BEARISH_FVG",
                "direction": "BEARISH",
                "bar_index": i,
                "time": b2["ist_str"],
                "low": low_edge,
                "high": high_edge,
                "mitigated": mitigated,
                "touched": touched,
            })
    active = [f for f in fvgs if not f["mitigated"]]
    return {"active": active[-6:], "recent": fvgs[-6:]}


def detect_order_blocks(bars, structure_events):
    """Identify institutional Order Blocks preceding BOS/CHOCH displacements."""
    obs = []
    n = len(bars)
    seen = set()
    for ev in structure_events:
        brk = ev["bar_index"]
        start = max(0, brk - 10)
        if ev["direction"] == "BULLISH":
            # Last bearish candle before the bullish displacement
            cand = None
            for idx in range(brk - 1, start - 1, -1):
                if bars[idx]["close"] < bars[idx]["open"]:
                    cand = idx
                    break
            if cand is not None and ("BULL", cand) not in seen:
                seen.add(("BULL", cand))
                ob_low = round(bars[cand]["low"], 2)
                ob_high = round(bars[cand]["high"], 2)
                invalidated = any(bars[k]["close"] < ob_low for k in range(brk + 1, n))
                mitigated = any(bars[k]["low"] <= ob_high and bars[k]["close"] >= ob_low for k in range(brk + 1, n))
                obs.append({
                    "type": "BULLISH_OB",
                    "direction": "BULLISH",
                    "bar_index": cand,
                    "time": bars[cand]["ist_str"],
                    "low": ob_low,
                    "high": ob_high,
                    "invalidated": invalidated,
                    "mitigated": mitigated,
                    "catalyst": ev["type"],
                })
        else:
            # Last bullish candle before the bearish displacement
            cand = None
            for idx in range(brk - 1, start - 1, -1):
                if bars[idx]["close"] > bars[idx]["open"]:
                    cand = idx
                    break
            if cand is not None and ("BEAR", cand) not in seen:
                seen.add(("BEAR", cand))
                ob_low = round(bars[cand]["low"], 2)
                ob_high = round(bars[cand]["high"], 2)
                invalidated = any(bars[k]["close"] > ob_high for k in range(brk + 1, n))
                mitigated = any(bars[k]["high"] >= ob_low and bars[k]["close"] <= ob_high for k in range(brk + 1, n))
                obs.append({
                    "type": "BEARISH_OB",
                    "direction": "BEARISH",
                    "bar_index": cand,
                    "time": bars[cand]["ist_str"],
                    "low": ob_low,
                    "high": ob_high,
                    "invalidated": invalidated,
                    "mitigated": mitigated,
                    "catalyst": ev["type"],
                })
    valid = [ob for ob in obs if not ob["invalidated"]]
    return {"active": valid[-6:], "recent": obs[-6:]}


def detect_liquidity_sweeps(bars, swing_highs, swing_lows, pdh=None, pdl=None, lookback_bars=8):
    """Detect recent liquidity sweeps (wick beyond swing/PDH/PDL followed by close back inside)."""
    sweeps = []
    if not bars:
        return sweeps
    n = len(bars)
    start_idx = max(0, n - lookback_bars)
    for i in range(start_idx, n):
        b = bars[i]
        # Check against prior swing highs and PDH (bearish liquidity sweep)
        sh_levels = [(sh["price"], f"SwingHigh@{sh['time']}") for sh in swing_highs if sh["index"] < i]
        if pdh is not None:
            sh_levels.append((pdh, "PDH"))
        for lvl, label in sh_levels:
            if b["high"] > lvl and b["close"] < lvl:
                sweeps.append({
                    "type": "BEARISH_LIQUIDITY_SWEEP",
                    "direction": "BEARISH",
                    "bar_index": i,
                    "time": b["ist_str"],
                    "swept_level": round(lvl, 2),
                    "source": label,
                    "wick_extreme": round(b["high"], 2),
                    "close": round(b["close"], 2),
                })
                break

        # Check against prior swing lows and PDL (bullish liquidity sweep)
        sl_levels = [(sl["price"], f"SwingLow@{sl['time']}") for sl in swing_lows if sl["index"] < i]
        if pdl is not None:
            sl_levels.append((pdl, "PDL"))
        for lvl, label in sl_levels:
            if b["low"] < lvl and b["close"] > lvl:
                sweeps.append({
                    "type": "BULLISH_LIQUIDITY_SWEEP",
                    "direction": "BULLISH",
                    "bar_index": i,
                    "time": b["ist_str"],
                    "swept_level": round(lvl, 2),
                    "source": label,
                    "wick_extreme": round(b["low"], 2),
                    "close": round(b["close"], 2),
                })
                break
    return sweeps[-6:]


def analyze_smc(bars, pdh=None, pdl=None, min_fvg_pts=3.0, left=2, right=2):
    """Run full SMC analysis (structure, BOS/CHOCH, OBs, FVGs, liquidity sweeps)."""
    if not bars or len(bars) < (left + right + 3):
        return {
            "available": False,
            "trend": "NEUTRAL",
            "latest_event": None,
            "events": [],
            "order_blocks": [],
            "fvgs": [],
            "liquidity_sweeps": [],
            "in_bullish_ob": None,
            "in_bearish_ob": None,
            "in_bullish_fvg": None,
            "in_bearish_fvg": None,
        }

    struct = detect_structure(bars, left=left, right=right)
    fvgs = detect_fvg(bars, min_gap_pts=min_fvg_pts)
    obs = detect_order_blocks(bars, struct["all_events"])
    all_sh, all_sl = find_swings(bars, left=left, right=right)
    sweeps = detect_liquidity_sweeps(bars, all_sh, all_sl, pdh=pdh, pdl=pdl, lookback_bars=8)

    last = bars[-1]
    c = last["close"]
    l = last["low"]
    h = last["high"]

    in_bull_ob = next(
        (ob for ob in reversed(obs["active"]) if ob["direction"] == "BULLISH" and l <= ob["high"] and c >= ob["low"]),
        None,
    )
    in_bear_ob = next(
        (ob for ob in reversed(obs["active"]) if ob["direction"] == "BEARISH" and h >= ob["low"] and c <= ob["high"]),
        None,
    )
    in_bull_fvg = next(
        (f for f in reversed(fvgs["active"]) if f["direction"] == "BULLISH" and l <= f["high"] and c >= f["low"]),
        None,
    )
    in_bear_fvg = next(
        (f for f in reversed(fvgs["active"]) if f["direction"] == "BEARISH" and h >= f["low"] and c <= f["high"]),
        None,
    )

    return {
        "available": True,
        "trend": struct["trend"],
        "swing_highs": struct["swing_highs"],
        "swing_lows": struct["swing_lows"],
        "latest_event": struct["latest_event"],
        "events": struct["events"],
        "order_blocks": obs["active"],
        "fvgs": fvgs["active"],
        "liquidity_sweeps": sweeps,
        "in_bullish_ob": in_bull_ob,
        "in_bearish_ob": in_bear_ob,
        "in_bullish_fvg": in_bull_fvg,
        "in_bearish_fvg": in_bear_fvg,
    }
