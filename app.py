import concurrent.futures
import io
import re
from datetime import datetime, time
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import streamlit as st
import streamlit.components.v1 as components
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

st.set_page_config(page_title="PSX Live Signal Alerts", layout="centered")

st.title("PSX Live Signal Alerts")
st.caption("Silent background analysis of candles, liquidity, volume & fundamentals — showing only clear signals.")

PKT = ZoneInfo("Asia/Karachi")


def get_market_status():
    now_pkt = datetime.now(PKT)
    weekday = now_pkt.weekday()
    current_time = now_pkt.time()

    if weekday >= 5:
        return False, "Market Closed (Weekend) — Showing signals from the last trading session."

    if weekday == 4:
        morning = time(9, 15) <= current_time <= time(12, 0)
        afternoon = time(14, 30) <= current_time <= time(16, 30)
        if morning or afternoon:
            return True, "Market Open (Friday Session)"
        return False, "Market Closed (Friday Break / After Hours) — Showing last session data."

    if time(9, 15) <= current_time <= time(15, 30):
        return True, "Market Open (Live Trading)"

    return False, "Market Closed (After Hours) — Showing signals from the last trading session."


is_open, status_msg = get_market_status()
if is_open:
    st.success(f"🟢 {status_msg}")
else:
    st.warning(f"🔴 {status_msg}")

auto_scan = st.toggle("Start Live Auto-Alerts (Every 30 Seconds)", value=False)

if "alerted_signals" not in st.session_state:
    st.session_state.alerted_signals = set()

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def play_chime():
    js_code = """
    <script>
        try {
            const ctx = new (window.AudioContext || window.webkitAudioContext)();
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = 'sine';
            osc.frequency.setValueAtTime(880, ctx.currentTime);
            osc.frequency.setValueAtTime(1100, ctx.currentTime + 0.15);
            gain.gain.setValueAtTime(0.3, ctx.currentTime);
            gain.gain.exponentialRampToValueAtTime(0.01, ctx.currentTime + 0.5);
            osc.connect(gain);
            gain.connect(ctx.destination);
            osc.start();
            osc.stop(ctx.currentTime + 0.5);
        } catch (e) {}
    </script>
    """
    components.html(js_code, height=0)


def normalize_market_df(df):
    df.columns = [str(c).strip().upper() for c in df.columns]
    rename_map = {}
    for col in df.columns:
        if col in ["SCRIP", "TICKER", "CODE"]:
            rename_map[col] = "SYMBOL"
        elif col in ["PRICE", "CLOSE", "LAST", "LTP"]:
            rename_map[col] = "CURRENT"
        elif col in ["PREV", "PREV CLOSE", "PREVIOUS"]:
            rename_map[col] = "LDCP"
        elif "CHANGE" in col and "%" in col:
            rename_map[col] = "CHANGE (%)"
        elif col in ["VOL", "TURNOVER"]:
            rename_map[col] = "VOLUME"
    return df.rename(columns=rename_map)


def fetch_market_data():
    """Tries PSX Data Portal first, then automatically falls back to Investify.pk."""
    sources = [
        ("PSX Data Portal", "https://psx.com.pk"),
        ("Investify.pk", "https://investify.pk"),
        ("PSX Summary", "https://psx.com.pk"),
    ]
    last_err = ""
    for source_name, url in sources:
        try:
            res = requests.get(url, headers=HEADERS, timeout=18, verify=False)
            if res.status_code == 200:
                tables = pd.read_html(io.StringIO(res.text))
                if tables:
                    df = pd.concat(tables, ignore_index=True)
                    df = normalize_market_df(df)
                    if "SYMBOL" in df.columns and "CURRENT" in df.columns:
                        return df, source_name, None
        except Exception as e:
            last_err = f"{source_name}: {e}"
    return None, None, last_err


def check_fundamentals_safe(symbol):
    try:
        url = f"https://psx.com.pk{symbol}"
        res = requests.get(url, headers=HEADERS, timeout=6, verify=False)
        match = re.search(r"P/E Ratio.*?(\d+\.\d+)", res.text, re.S)
        if match:
            pe = float(match.group(1))
            if pe > 35:
                return False
    except Exception:
        pass
    return True


def analyze_stock_silently(row):
    sym = str(row["SYMBOL"]).strip().split()[0]
    curr = row["CURRENT"]
    ldcp = row.get("LDCP", np.nan)
    high_p = row.get("HIGH", np.nan)
    vol = int(row["VOLUME"])
    change_pct = row.get("CHANGE (%)", ((curr - ldcp) / ldcp * 100) if pd.notna(ldcp) and ldcp else 0.0)

    if pd.isna(ldcp) or ldcp == 0:
        if pd.notna(change_pct) and change_pct != -100:
            ldcp = curr / (1 + (change_pct / 100.0))
        else:
            ldcp = curr

    upper_cap = max(ldcp * 1.10, ldcp + 1.0)
    lower_cap = min(ldcp * 0.90, ldcp - 1.0)

    # Try detailed 5-min intraday candles from PSX Data Portal
    try:
        intra_url = f"https://psx.com.pk{sym}"
        res = requests.get(intra_url, headers=HEADERS, timeout=8, verify=False).json()
        ticks = res.get("data", [])
        if ticks and len(ticks) >= 80:
            df_t = pd.DataFrame(ticks, columns=["time", "price", "vol"]).iloc[::-1].reset_index(drop=True)
            prices = df_t["price"].values
            vols = df_t["vol"].values

            vwap = np.average(prices, weights=vols) if np.sum(vols) > 0 else np.mean(prices)
            df_t["dt"] = pd.to_datetime(df_t["time"], unit="s", utc=True).dt.tz_convert("Asia/Karachi")
            candles = df_t.set_index("dt")["price"].resample("5min").ohlc().dropna()

            if len(candles) >= 4:
                session_date = candles.index[-1].strftime("%d %b %Y")
                prev_low = candles["low"].iloc[:-1].min()
                prev_high = candles["high"].iloc[:-1].max()
                last_candle = candles.iloc[-1]

                signal_label = None
                priority = 0

                if curr >= upper_cap * 0.985 and curr >= vwap:
                    signal_label = "High Chance of UPPER CAP (Approaching Lock)"
                    priority = 5
                elif curr <= lower_cap * 1.015 and curr <= vwap:
                    signal_label = "High Chance of LOWER CAP (Heavy Selling)"
                    priority = 5
                elif last_candle["low"] < prev_low and curr > prev_low and curr >= vwap:
                    signal_label = "Liquidity Sweep Completed (Likely to Reverse Up)"
                    priority = 4
                elif curr >= prev_high * 0.996 and curr >= vwap and change_pct > 1.0:
                    signal_label = (
                        "Breaking Out Above Resistance (Bullish Move)"
                        if curr > prev_high
                        else "Close to Breakout (Testing Day High)"
                    )
                    priority = 3
                elif (
                    candles["high"].iloc[-1] > candles["high"].iloc[-2]
                    and candles["low"].iloc[-1] > candles["low"].iloc[-2]
                    and curr > vwap
                    and change_pct > 1.2
                ):
                    signal_label = "Moving Up (Strong Uptrend Structure)"
                    priority = 2

                if signal_label:
                    if "LOWER CAP" not in signal_label and not check_fundamentals_safe(sym):
                        return None
                    return {
                        "Stock": sym,
                        "Price": round(curr, 2),
                        "Change (%)": round(change_pct, 2),
                        "Signal": signal_label,
                        "Session Date": session_date,
                        "Priority": priority,
                        "Volume": vol,
                    }
                return None
    except Exception:
        pass

    # Fallback analysis using Investify / Market Watch daily quotes
    session_date = datetime.now(PKT).strftime("%d %b %Y")
    signal_label = None
    priority = 0

    if curr >= upper_cap * 0.985 or change_pct >= 8.5:
        signal_label = "High Chance of UPPER CAP (Approaching Lock)"
        priority = 5
    elif curr <= lower_cap * 1.015 or change_pct <= -8.5:
        signal_label = "High Chance of LOWER CAP (Heavy Selling)"
        priority = 5
    elif pd.notna(high_p) and high_p > 0 and curr >= high_p * 0.995 and change_pct >= 2.0:
        signal_label = "Close to Breakout (Holding Near Day High)"
        priority = 3
    elif change_pct >= 3.0 and vol >= 500000:
        signal_label = "Moving Up (Strong Volume Momentum)"
        priority = 2

    if not signal_label:
        return None

    return {
        "Stock": sym,
        "Price": round(curr, 2),
        "Change (%)": round(change_pct, 2),
        "Signal": signal_label,
        "Session Date": session_date,
        "Priority": priority,
        "Volume": vol,
    }


def execute_scan():
    now_str = datetime.now(PKT).strftime("%I:%M:%S %p PKT")
    market_open, _ = get_market_status()

    with st.spinner("Fetching PSX & Investify.pk data..."):
        df, source_used, err = fetch_market_data()
        if df is None:
            st.error(f"Could not fetch market data: {err}")
            return

        st.caption(f"Data Source: **{source_used}**")

        for col in ["LDCP", "OPEN", "HIGH", "LOW", "CURRENT", "VOLUME"]:
            if col in df.columns:
                df[col] = pd.to_numeric(df[col].astype(str).str.replace(",", ""), errors="coerce")


