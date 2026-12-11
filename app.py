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

st.set_page_config(page_title="PSX Live Signal Alerts", layout="centered")

st.title("PSX Live Signal Alerts")
st.caption("Silent background analysis of candles, liquidity, volume & fundamentals — showing only clear signals.")

PKT = ZoneInfo("Asia/Karachi")


def get_market_status():
    """Checks if PSX is currently open based on Pakistan Standard Time."""
    now_pkt = datetime.now(PKT)
    weekday = now_pkt.weekday()  # 0=Mon, 4=Fri, 5=Sat, 6=Sun
    current_time = now_pkt.time()

    # Weekend check (Saturday & Sunday)
    if weekday >= 5:
        return False, "Market Closed (Weekend) — Showing signals from the last trading session."

    # Friday session: 9:15 AM to 12:00 PM & 2:30 PM to 4:30 PM
    if weekday == 4:
        morning = time(9, 15) <= current_time <= time(12, 0)
        afternoon = time(14, 30) <= current_time <= time(16, 30)
        if morning or afternoon:
            return True, "Market Open (Friday Session)"
        return False, "Market Closed (Friday Break / After Hours) — Showing last session data."

    # Monday to Thursday session: 9:15 AM to 3:30 PM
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

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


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


def check_fundamentals_safe(symbol):
    """Checks if P/E ratio is within a healthy range from PSX Data Portal."""
    try:
        url = f"https://psx.com.pk{symbol}"
        res = requests.get(url, headers=HEADERS, timeout=5)
        match = re.search(r"P/E Ratio.*?(\d+\.\d+)", res.text, re.S)
        if match:
            pe = float(match.group(1))
            if pe > 35:
                return False
    except Exception:
        pass
    return True


def analyze_stock_silently(row):
    # Clean symbol name (keeps only primary ticker letters/numbers)
    sym = str(row["SYMBOL"]).strip().split()[0]
    curr = row["CURRENT"]
    ldcp = row["LDCP"]
    vol = int(row["VOLUME"])
    change_pct = row.get("CHANGE (%)", ((curr - ldcp) / ldcp * 100) if ldcp else 0.0)

    try:
        intra_url = f"https://psx.com.pk{sym}"
        res = requests.get(intra_url, headers=HEADERS, timeout=6).json()
        ticks = res.get("data", [])
        if not ticks or len(ticks) < 80:
            return None

        df_t = pd.DataFrame(ticks, columns=["time", "price", "vol"]).iloc[::-1].reset_index(drop=True)
        prices = df_t["price"].values
        vols = df_t["vol"].values

        vwap = np.average(prices, weights=vols) if np.sum(vols) > 0 else np.mean(prices)

        df_t["dt"] = pd.to_datetime(df_t["time"], unit="s", utc=True).dt.tz_convert("Asia/Karachi")
        candles = df_t.set_index("dt")["price"].resample("5min").ohlc().dropna()
        if len(candles) < 4:
            return None

        last_session_date = candles.index[-1].strftime("%d %b %Y")
        prev_low = candles["low"].iloc[:-1].min()
        prev_high = candles["high"].iloc[:-1].max()
        last_candle = candles.iloc[-1]

        # PSX 10% (or Rs. 1) Circuit Breaker Limits
        upper_cap = max(ldcp * 1.10, ldcp + 1.0)
        lower_cap = min(ldcp * 0.90, ldcp - 1.0)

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
        elif (
            candles["high"].iloc[-1] > candles["high"].iloc[-2]
            and candles["low"].iloc[-1] > candles["low"].iloc[-2]
            and curr > vwap
            and change_pct > 1.2
        ):
            signal_label = "Moving Up (Strong Uptrend Structure)"
            priority = 2

        if not signal_label:
            return None

        if "LOWER CAP" not in signal_label:
            if not check_fundamentals_safe(sym):
                return None

        return {
            "Stock": sym,
            "Price": curr,
            "Change (%)": round(change_pct, 2),
            "Signal": signal_label,
            "Session Date": last_session_date,
            "Priority": priority,
            "Volume": vol,
        }

    except Exception:
        return None


def execute_scan():
    now_str = datetime.now(PKT).strftime("%I:%M:%S %p PKT")
    market_open, _ = get_market_status()

    with st.spinner("Analyzing PSX charts, liquidity & fundamentals..."):
        try:
            url = "https://psx.com.pk"
            html_text = requests.get(url, headers=HEADERS, timeout=15).text
            tables = pd.read_html(io.StringIO(html_text))
            if not tables:
                st.warning("Could not load Market Watch table from PSX.")
                return

            df = pd.concat(tables, ignore_index=True)
            df.columns = [str(c).strip().upper() for c in df.columns]

            if "SYMBOL" not in df.columns:
                st.warning("Unexpected table format on PSX Market Watch.")
                return

            for col in ["LDCP", "OPEN", "HIGH", "LOW", "CURRENT", "VOLUME"]:
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col].astype(str).str.replace(",", ""), errors="coerce")

            if "CHANGE (%)" in df.columns:
                df["CHANGE (%)"] = pd.to_numeric(df["CHANGE (%)"].astype(str).str.replace("%", ""), errors="coerce")
            elif "LDCP" in df.columns and "CURRENT" in df.columns:
                df["CHANGE (%)"] = ((df["CURRENT"] - df["LDCP"]) / df["LDCP"]) * 100

            active_df = (
                df.dropna(subset=["CURRENT", "VOLUME"])
                .query("VOLUME >= 100000")
                .sort_values(by="VOLUME", ascending=False)
                .head(80)
            )

            results = []
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
                futures = [executor.submit(analyze_stock_silently, row) for _, row in active_df.iterrows()]
                for future in concurrent.futures.as_completed(futures):
                    res = future.result()
                    if res:
                        results.append(res)

            if not results:
                if market_open:
                    st.info(f"[{now_str}] Watching live market... No breakout, sweep, or cap alert right now.")
                else:
                    st.info(f"[{now_str}] Market is closed. No breakout, sweep, or cap signals found in the last session's data.")
                return

            res_df = pd.DataFrame(results).sort_values(by=["Priority", "Volume"], ascending=[False, False])
            session_date = res_df["Session Date"].iloc[0]

            new_alerts = []
            for _, r in res_df.iterrows():
                alert_key = f"{r['Stock']}_{r['Signal']}_{session_date}"
                if alert_key not in st.session_state.alerted_signals:
                    st.session_state.alerted_signals.add(alert_key)
                    new_alerts.append(f"{r['Stock']}: {r['Signal']}")

            if new_alerts and market_open:
                play_chime()
                st.toast(new_alerts[0], icon="🚨")
                for alert_msg in new_alerts:
                    st.error(f"NEW LIVE ALERT ({now_str}) — {alert_msg}")

            if market_open:
                st.subheader(f"Live Signals ({now_str})")
            else:
                st.subheader(f"Last Trading Session Signals ({session_date})")

            st.dataframe(
                res_df[["Stock", "Price", "Change (%)", "Signal", "Session Date"]],
                use_container_width=True,
                hide_index=True,
            )

        except Exception as e:
            st.error(f"Connection Error: {e}")


@st.fragment(run_every=30)
def auto_scanner_fragment():
    execute_scan()


if auto_scan:
    auto_scanner_fragment()
elif st.button("Scan Signals Now", use_container_width=True):
    execute_scan()
