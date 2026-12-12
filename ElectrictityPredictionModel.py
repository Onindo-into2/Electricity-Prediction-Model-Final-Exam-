# Tomorrow's electricity demand predictor (Bangladesh)
import os
import pandas as pd
import numpy as np
import streamlit as st
from sklearn.ensemble import RandomForestRegressor
from sklearn.model_selection import train_test_split
from sklearn.metrics import r2_score, mean_absolute_error, mean_squared_error

# xgboost is optional, app still runs with random forest if it is not installed
try:
    from xgboost import XGBRegressor
    has_xgb = True
except ImportError:
    has_xgb = False

st.title("Bangladesh Electricity Demand Predictor")
if not has_xgb:
    st.warning("xgboost is not installed, so only Random Forest is shown. Run: pip install xgboost")

TARGET = "Max. Demand at eve. peak (Generation end)"
TEMP = "Maximum Temperature in Dhaka was"
BAD_TEXT = ["_", "-", "--", "?", "n/a", "na", "nan", "none", "null", ""]


def read_file():
    # look for the csv or xlsx in the current folder and in colab's /content
    for folder in [".", "/content"]:
        for name in ["Bangladesh_Electricity_Dataset_2019_2026.csv",
                     "Bangladesh_Electricity_Dataset_2019_2026.xlsx"]:
            path = os.path.join(folder, name)
            if os.path.exists(path):
                if name.endswith(".xlsx"):
                    return pd.read_excel(path)
                return pd.read_csv(path)
    st.error("Dataset file not found. Keep it in the same folder as app.py")
    st.stop()


@st.cache_data
def load_data():
    df = read_file()
    print("BEFORE CLEANING")
    df.info()
    print(df.isnull().sum())
    nulls_before = int(df.isnull().sum().sum())

    # fix dates, remove duplicate rows and duplicate dates
    df["Date"] = pd.to_datetime(df["Date"], errors="coerce")
    df = df.dropna(subset=["Date"])
    df = df.drop_duplicates()
    df = df.drop_duplicates(subset="Date", keep="last")
    df = df.sort_values("Date").reset_index(drop=True)

    # drop columns with more than 50% missing
    df = df.drop(columns=df.columns[df.isnull().mean() > 0.5])

    # text columns: strip, lowercase, fix fake missing values, convert numbers stored as text
    for c in df.select_dtypes(include=["object", "string"]).columns:
        df[c] = df[c].astype(str).str.strip().str.lower()
        df[c] = df[c].replace(BAD_TEXT, np.nan)
        num = pd.to_numeric(df[c].str.replace(r"[^0-9.\-]", "", regex=True), errors="coerce")
        if num.notna().mean() > 0.8:
            df[c] = num

    # impossible values -> missing (negative demand, strange temperature)
    df.loc[df[TARGET] <= 0, TARGET] = np.nan
    df.loc[(df[TEMP] < 10) | (df[TEMP] > 50), TEMP] = np.nan

    # fill missing: numbers -> neighbour days, then median, text -> mode
    num_cols = df.select_dtypes(include="number").columns
    df[num_cols] = df[num_cols].interpolate(limit_direction="both")
    df[num_cols] = df[num_cols].fillna(df[num_cols].median())
    for c in df.select_dtypes(include=["object", "string"]).columns:
        df[c] = df[c].fillna(df[c].mode()[0])

    # clip outliers in the target using IQR
    q1, q3 = df[TARGET].quantile(0.25), df[TARGET].quantile(0.75)
    df[TARGET] = df[TARGET].clip(q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1))

    print("AFTER CLEANING")
    df.info()
    print(df.isnull().sum())

    # keep needed columns, add missing days
    df = df[["Date", TARGET, TEMP, "Holiday_cat"]]
    df = df.set_index("Date").asfreq("D")
    df = df.interpolate(limit_direction="both").reset_index()
    df.columns = ["date", "demand", "temp", "holiday"]
    df["holiday"] = df["holiday"].round().astype(int)
    nulls_after = int(df.isnull().sum().sum())
    print("Final null values:", nulls_after)
    return df, nulls_before, nulls_after


@st.cache_resource
def train_model(df):
    d = pd.DataFrame()
    d["today"] = df["demand"]
    d["lag1"] = df["demand"].shift(1)              # yesterday
    d["lag7"] = df["demand"].shift(7)              # 7 days ago
    d["avg7"] = df["demand"].rolling(7).mean()     # last 7 days average
    d["temp"] = df["temp"]
    d["dow"] = (df["date"] + pd.Timedelta(days=1)).dt.dayofweek   # tomorrow's weekday
    d["month"] = (df["date"] + pd.Timedelta(days=1)).dt.month
    d["holiday"] = df["holiday"].shift(-1)         # tomorrow's holiday type
    d["change"] = df["demand"].shift(-1) - df["demand"]   # target: change from today
    d = d.dropna()     # only the first 7 rows and the last row are dropped here

    X = d.drop(columns="change")
    y = d["change"]
    # no shuffle because this is time series data
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, shuffle=False)

    models = {
        "Random Forest": RandomForestRegressor(n_estimators=200, min_samples_leaf=5, random_state=42),
    }
    if has_xgb:
        models["XGBoost"] = XGBRegressor(n_estimators=300, learning_rate=0.05, max_depth=4, random_state=42)
    results = []
    for name, model in models.items():
        model.fit(X_train, y_train)
        y_pred = model.predict(X_test) + X_test["today"]
        y_true = y_test + X_test["today"]
        r2 = r2_score(y_true, y_pred)
        mae = mean_absolute_error(y_true, y_pred)
        rmse = np.sqrt(mean_squared_error(y_true, y_pred))
        print(name, "R2:", r2, "MAE:", mae, "RMSE:", rmse)
        results.append([name, round(r2, 3), round(mae), round(rmse)])
    results = pd.DataFrame(results, columns=["Model", "R2", "MAE (MW)", "RMSE (MW)"])
    return models, results


df, nulls_before, nulls_after = load_data()
models, results = train_model(df)

with st.expander("Data cleaning report"):
    st.write("Rows after cleaning: %d" % len(df))
    st.write("Null values before cleaning: %d" % nulls_before)
    st.write("Null values after cleaning: %d" % nulls_after)

st.subheader("Model comparison (test data)")
st.table(results)

choice = st.selectbox("Choose model", list(models.keys()))
score = results[results["Model"] == choice].iloc[0]
st.write("%s score -> R2: %.3f | MAE: %.0f MW | RMSE: %.0f MW" % (choice, score["R2"], score["MAE (MW)"], score["RMSE (MW)"]))

# default values = last row of the dataset
last = df.iloc[-1]
st.subheader("Enter today's data")
today = st.number_input("Today's peak demand (MW)", value=float(last["demand"]))
lag1 = st.number_input("Yesterday's peak demand (MW)", value=float(df["demand"].iloc[-2]))
lag7 = st.number_input("Peak demand 7 days ago (MW)", value=float(df["demand"].iloc[-8]))
avg7 = st.number_input("Average peak demand of last 7 days (MW)", value=float(df["demand"].iloc[-7:].mean()))
temp = st.number_input("Today's max temperature in Dhaka (C)", value=float(last["temp"]))
tomorrow = st.date_input("Tomorrow's date", value=(last["date"] + pd.Timedelta(days=1)).date())
holiday = st.selectbox("Tomorrow is a holiday? (0 = no, 1-3 = holiday type)", [0, 1, 2, 3])

if st.button("Predict tomorrow's demand"):
    row = pd.DataFrame([[today, lag1, lag7, avg7, temp, tomorrow.weekday(), tomorrow.month, holiday]],
                       columns=["today", "lag1", "lag7", "avg7", "temp", "dow", "month", "holiday"])
    pred = today + models[choice].predict(row)[0]
    st.success("%s predicts %.0f MW for %s" % (choice, pred, tomorrow))

st.subheader("Recent demand")
st.line_chart(df.set_index("date")["demand"].tail(120))
