#!/usr/bin/env python3
"""Technical indicators for NIFTY 50 intraday analysis.

Computes EMA 5, EMA 26, EMA 20/50 (HTF), Wilder RSI (14), intraday VWAP,
volume surge ratio, ATR (14), and Support & Resistance levels (PDH/PDL/PDC,
floor pivots, and swing clusters). Never fabricates VWAP or volume when
volume is zero.
"""


def ema(values, period):
    """Return list of EMA values aligned with input list (None until period-1)."""
    n = len(values)
    out = [None] * n
    if n < period or period <= 0:
        return out
    k = 2.0 / (period + 1.0)
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, n):
        cur = values[i] * k + prev * (1.0 - k)
        out[i] = cur
        prev = cur
    return out


def rsi_wilder(closes, period=14):
    """Return Wilder's RSI(14) series aligned with closes (None before period)."""
    n = len(closes)
    out = [None] * n
    if n <= period or period <= 0:
        return out
    gains = []
    losses = []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    if avg_loss == 0:
        out[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - (100.0 / (1.0 + rs))
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        gain = max(diff, 0.0)
        loss = max(-diff, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def atr(bars, period=14):
    """Return Average True Range series aligned with bars."""
    n = len(bars)
    out = [None] * n
    if n < 2 or period <= 0:
        return out
    trs = [bars[0]["high"] - bars[0]["low"]]
    for i in range(1, n):
        h = bars[i]["high"]
        l = bars[i]["low"]
        pc = bars[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    if n < period:
        out[-1] = sum(trs) / len(trs)
        return out
    cur = sum(trs[:period]) / period
    out[period - 1] = cur
    for i in range(period, n):
        cur = (cur * (period - 1) + trs[i]) / period
        out[i] = cur
    return out


def session_vwap(bars):
    """Compute intraday VWAP resetting on each IST date.

    Returns (vwap_series, has_volume). If total volume on the latest session
    is zero, returns ([None, ...], False) rather than fabricating VWAP.
    """
    if not bars:
        return [], False
    total_vol = sum(b.get("volume", 0) or 0 for b in bars)
    if total_vol <= 0:
        return [None] * len(bars), False
    out = []
    cur_date = None
    cum_pv = 0.0
    cum_v = 0.0
    for b in bars:
        d = b["ist_date"]
        if d != cur_date:
            cur_date = d
            cum_pv = 0.0
            cum_v = 0.0
        vol = float(b.get("volume") or 0.0)
        tp = (b["high"] + b["low"] + b["close"]) / 3.0
        if vol > 0:
            cum_pv += tp * vol
            cum_v += vol
        out.append(cum_pv / cum_v if cum_v > 0 else None)
    latest_date = bars[-1]["ist_date"]
    latest_vol = sum((b.get("volume") or 0) for b in bars if b["ist_date"] == latest_date)
    return out, latest_vol > 0


def volume_stats(bars, lookback=20):
    """Analyze latest completed bar volume against rolling average."""
    if not bars:
        return {"available": False, "latest": 0, "avg": None, "ratio": None, "status": "NO_DATA"}
    vols = [float(b.get("volume") or 0.0) for b in bars]
    if sum(vols[-min(len(vols), lookback):]) <= 0:
        return {"available": False, "latest": 0, "avg": None, "ratio": None, "status": "ZERO_VOLUME"}
    latest = vols[-1]
    window = [v for v in vols[-(lookback + 1):-1] if v > 0]
    if not window:
        return {"available": True, "latest": latest, "avg": None, "ratio": None, "status": "INSUFFICIENT_HISTORY"}
    avg = sum(window) / len(window)
    ratio = latest / avg if avg > 0 else None
    if ratio is None:
        status = "UNKNOWN"
    elif ratio >= 1.3:
        status = "HIGH_VOLUME"
    elif ratio >= 0.8:
        status = "NORMAL_VOLUME"
    else:
        status = "LOW_VOLUME"
    return {"available": True, "latest": latest, "avg": avg, "ratio": ratio, "status": status}


def _cluster_levels(levels, tolerance):
    if not levels:
        return []
    ordered = sorted(levels)
    clusters = [[ordered[0]]]
    for lvl in ordered[1:]:
        if abs(lvl - clusters[-1][-1]) <= tolerance:
            clusters[-1].append(lvl)
        else:
            clusters.append([lvl])
    return [round(sum(c) / len(c), 2) for c in clusters]


def support_resistance(bars_5m, bars_15m, bars_1d=None, current_price=None):
    """Compute PDH/PDL/PDC, classic pivots, and nearby support/resistance levels."""
    res = {
        "pdh": None, "pdl": None, "pdc": None,
        "pivot": None, "r1": None, "r2": None, "s1": None, "s2": None,
        "supports": [], "resistances": [],
    }
    if current_price is None and bars_5m:
        current_price = bars_5m[-1]["close"]

    # Determine previous completed daily session from daily bars or 15m/5m grouping
    prev_h = prev_l = prev_c = None
    if bars_1d and len(bars_1d) >= 2:
        last_intraday_date = bars_5m[-1]["ist_date"] if bars_5m else bars_1d[-1]["ist_date"]
        completed = [b for b in bars_1d if b["ist_date"] < last_intraday_date]
        if not completed and len(bars_1d) >= 2:
            completed = bars_1d[:-1]
        if completed:
            prev = completed[-1]
            prev_h, prev_l, prev_c = prev["high"], prev["low"], prev["close"]
    elif bars_5m:
        latest_date = bars_5m[-1]["ist_date"]
        prev_bars = [b for b in bars_5m if b["ist_date"] < latest_date]
        if prev_bars:
            pd_date = prev_bars[-1]["ist_date"]
            day_bars = [b for b in prev_bars if b["ist_date"] == pd_date]
            prev_h = max(b["high"] for b in day_bars)
            prev_l = min(b["low"] for b in day_bars)
            prev_c = day_bars[-1]["close"]

    if prev_h is not None and prev_l is not None and prev_c is not None:
        p = (prev_h + prev_l + prev_c) / 3.0
        res.update({
            "pdh": round(prev_h, 2),
            "pdl": round(prev_l, 2),
            "pdc": round(prev_c, 2),
            "pivot": round(p, 2),
            "r1": round(2 * p - prev_l, 2),
            "r2": round(p + (prev_h - prev_l), 2),
            "s1": round(2 * p - prev_h, 2),
            "s2": round(p - (prev_h - prev_l), 2),
        })

    # Collect swing highs/lows from 15m (and 5m) bars for dynamic S&R
    swing_highs = []
    swing_lows = []
    src = bars_15m if len(bars_15m or []) >= 10 else bars_5m
    if src and len(src) >= 5:
        recent = src[-120:]
        for i in range(2, len(recent) - 2):
            h = recent[i]["high"]
            l = recent[i]["low"]
            if h >= recent[i - 1]["high"] and h >= recent[i - 2]["high"] and h > recent[i + 1]["high"] and h > recent[i + 2]["high"]:
                swing_highs.append(h)
            if l <= recent[i - 1]["low"] and l <= recent[i - 2]["low"] and l < recent[i + 1]["low"] and l < recent[i + 2]["low"]:
                swing_lows.append(l)

    candidates = list(swing_highs) + list(swing_lows)
    for k in ("pdh", "pdl", "pdc", "pivot", "r1", "r2", "s1", "s2"):
        if res[k] is not None:
            candidates.append(res[k])

    tol = max(10.0, (current_price or 25000.0) * 0.0008)
    clustered = _cluster_levels(candidates, tol)
    if current_price is not None:
        res["supports"] = sorted([lvl for lvl in clustered if lvl < current_price], reverse=True)[:5]
        res["resistances"] = sorted([lvl for lvl in clustered if lvl > current_price])[:5]
    return res


def analyze_timeframe_indicators(bars, volume_bars=None):
    """Compute EMA 5, EMA 26, EMA 20/50, RSI 14, ATR 14, VWAP & Volume on a bar series."""
    if not bars:
        return {"available": False}
    closes = [b["close"] for b in bars]
    ema5 = ema(closes, 5)
    ema26 = ema(closes, 26)
    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    rsi = rsi_wilder(closes, 14)
    atr14 = atr(bars, 14)

    vwap_series, has_vol = session_vwap(bars)
    vol_info = volume_stats(bars)
    vwap_source = "direct"

    # If primary index bars lack volume (e.g. Yahoo ^NSEI), align proxy ETF bars if provided
    proxy_vwap_val = None
    proxy_close_val = None
    if not has_vol and volume_bars:
        p_vwap, p_has_vol = session_vwap(volume_bars)
        p_vol_info = volume_stats(volume_bars)
        if p_has_vol and p_vwap[-1] is not None:
            proxy_vwap_val = p_vwap[-1]
            proxy_close_val = volume_bars[-1]["close"]
            vol_info = p_vol_info
            vwap_source = "proxy_etf"

    last_close = closes[-1]
    e5 = ema5[-1]
    e26 = ema26[-1]
    e5_prev = ema5[-2] if len(ema5) >= 2 else None
    e26_prev = ema26[-2] if len(ema26) >= 2 else None

    ema_cross = "NONE"
    if e5 is not None and e26 is not None and e5_prev is not None and e26_prev is not None:
        if e5_prev <= e26_prev and e5 > e26:
            ema_cross = "BULLISH_CROSS"
        elif e5_prev >= e26_prev and e5 < e26:
            ema_cross = "BEARISH_CROSS"

    ema_bias = "NEUTRAL"
    if e5 is not None and e26 is not None:
        if e5 > e26 and last_close > e5:
            ema_bias = "BULLISH"
        elif e5 < e26 and last_close < e5:
            ema_bias = "BEARISH"
        elif e5 > e26:
            ema_bias = "BULLISH_WEAK"
        elif e5 < e26:
            ema_bias = "BEARISH_WEAK"

    if vwap_source == "direct" and vwap_series[-1] is not None:
        vwap_val = round(vwap_series[-1], 2)
        vwap_bias = "ABOVE" if last_close > vwap_val else ("BELOW" if last_close < vwap_val else "AT")
        vwap_dist_pct = round(((last_close - vwap_val) / vwap_val) * 100.0, 3)
    elif vwap_source == "proxy_etf" and proxy_vwap_val is not None:
        vwap_val = round(proxy_vwap_val, 2)
        vwap_bias = "ABOVE" if proxy_close_val > proxy_vwap_val else ("BELOW" if proxy_close_val < proxy_vwap_val else "AT")
        vwap_dist_pct = round(((proxy_close_val - proxy_vwap_val) / proxy_vwap_val) * 100.0, 3)
    else:
        vwap_val = None
        vwap_bias = "UNAVAILABLE"
        vwap_dist_pct = None
        vwap_source = "unavailable"

    return {
        "available": True,
        "bar_count": len(bars),
        "last_time_ist": bars[-1]["ist_str"],
        "last_close": round(last_close, 2),
        "ema5": round(e5, 2) if e5 is not None else None,
        "ema26": round(e26, 2) if e26 is not None else None,
        "ema20": round(ema20[-1], 2) if ema20[-1] is not None else None,
        "ema50": round(ema50[-1], 2) if ema50[-1] is not None else None,
        "ema_bias": ema_bias,
        "ema_cross": ema_cross,
        "rsi14": round(rsi[-1], 2) if rsi[-1] is not None else None,
        "atr14": round(atr14[-1], 2) if atr14[-1] is not None else None,
        "vwap": vwap_val,
        "vwap_source": vwap_source,
        "vwap_bias": vwap_bias,
        "vwap_dist_pct": vwap_dist_pct,
        "volume": vol_info,
    }
