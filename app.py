

def fetch_market_data():

    url = "https://investify.pk"

    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=20
        )

        response.raise_for_status()

        tables = pd.read_html(io.StringIO(response.text))

        if not tables:
            return None, None, "No stock tables found on Investify."

        for table in tables:

            df = normalize_market_df(table)

            if not {"SYMBOL", "CURRENT"}.issubset(df.columns):
                continue

            if "VOLUME" not in df.columns:
                continue

            for col in ["CURRENT", "LDCP", "VOLUME", "CHANGE (%)", "HIGH"]:

                if col in df.columns:

                    df[col] = df[col].apply(clean_number)

            df = df.dropna(
                subset=["SYMBOL", "CURRENT", "VOLUME"]
            )

            if not df.empty:

                return df, "Investify", None

        return None, None, (
            "Investify loaded, but no table with the required "
            "stock symbol, current price and volume columns was found."
        )

    except Exception as e:

        return None, None, f"Investify error: {str(e)}"
