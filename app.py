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

st.set_page_config(page_title="PSX Live & Historical Signal Alerts", layout="centered")

st.title("PSX Live & Past Session Signals")
st.caption("Analyzes live intraday charts, past EOD sessions, liquidity sweeps, volume & fundamentals.")

PKT = ZoneInfo("Asia/Karachi")


def get_market_status():
    now_pkt = datetime.now(PKT)
    weekday = now_pkt.weekday()
    current_time = now_pkt.time()

    if weekday >= 5:
        return False, "Market Closed (Weekend) — Showing signals from past trading sessions."

    if weekday == 4:
        morning = time(9, 15) <= current_time <= time(12, 0)
        afternoon = time(14, 30) <= current_time <= time(16, 30)
        if morning or afternoon:
            return True, "Market Open (Friday Live Session)"
        return False, "Market Closed (Friday Break / After Hours) — Showing past session data."

    if time(9, 15) <= current_time <= time(15, 30):
        return True, "Market Open (Live Trading)"

    return False, "Market Closed (After Hours) — Showing signals from past trading sessions."


is_open, status_msg = get_market_status()
if is_open:
    st.success(f"🟢 {status_msg}")
else:
    st.warning(f"🔴 {status_msg}")

col1, col2 = st.columns(2)
with col1:
    scan_mode = st.selectbox(
        "Analysis Mode",
        ["Live / Last Session (Intraday)", "Past Sessions (Historical EOD Charts)"],
        index=0 if is_open else 1,
    )
with col2:
    lookback_days = st.slider("Past Sessions to Check (Days)", min_value=5, max_value=30, value=10)

auto_scan = st.toggle("Start Live Auto-Alerts (Every 30 Seconds)", value=False, disabled=(not is_open))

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


def analyze_past_eod_sessions(row, days):
    sym = str(row["SYMBOL"]).strip().split()[0]
    vol = int(row["VOLUME"])

    try:
        eod_url = f"https://psx.com.pk{sym}"
        res = requests.get(eod_url, headers=HEADERS, timeout=10, verify=False).json()
        records = res.get("data", [])
        if not records or len(records) < days + 2:
            return None

        if len(records[0]) >= 6:
            df_eod = pd.DataFrame(records, columns=["time", "open", "high", "low", "close", "vol"])
        else:
            df_eod = pd.DataFrame(records, columns=["time", "close", "vol"])
            df_eod["open"] = df_eod["close"]
            df_eod["high"] = df_eod["close"]
            df_eod["low"] = df_eod["close"]

        df_eod = df_eod.iloc[::-1].reset_index(drop=True)
        recent = df_eod.tail(days).reset_index(drop=True)

        last_row = recent.iloc[-1]
        prev_sessions = recent.iloc[:-1]
        last_date = pd.to_datetime(last_row["time"], unit="s", utc=True).tz_convert("Asia/Karachi").strftime("%d %b %Y")

        last_close = float(last_row["close"])
        last_low = float(last_row["low"])
        prev_high = float(prev_sessions["high"].max())
        prev_low = float(prev_sessions["low"].min())
        avg_vol = float(prev_sessions["vol"].mean())
        period_start_close = float(recent.iloc[0]["close"])
        period_change = ((last_close - period_start_close) / period_start_close * 100) if period_start_close else 0.0

        signal_label = None
        priority = 0

        if last_low < prev_low and last_close > prev_low:
            signal_label = f"Multi-Session Liquidity Sweep ({days}D Low Reclaimed)"
            priority = 4
        elif last_close > prev_high and float(last_row["vol"]) >= avg_vol * 1.2:
            signal_label = f"Multi-Session Breakout (Above {days}D High)"
            priority = 3
        elif last_close >= prev_high * 0.985 and period_change > 3.0:
            signal_label = f"Testing {days}-Session Resistance (Bullish)"
            priority = 2
        elif period_change >= 8.0 and float(last_row["vol"]) > avg_vol:
            signal_label = f"Strong {days}-Session Uptrend (+{round(period_change, 1)}%)"
            priority = 1

        if not signal_label:
            return None

        if not check_fundamentals_safe(sym):
            return None

        return {
            "Stock": sym,
            "Price": round(last_close, 2),
            "Change (%)": round(period_change, 2),
            "Signal": signal_label,
            "Session Date": last_date,
            "Priority": priority,
            "Volume": vol,
        }
    except Exception:
        return None


def analyze_intraday_session(row):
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
            if curr > prev_high:
                signal_label = "Breaking Out Above Resistance (Bullish Move)"
            else:
                signal_label = "Close to Breakout (Testing Day High)"
            priority = 3

