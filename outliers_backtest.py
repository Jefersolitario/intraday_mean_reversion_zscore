import yaml
# import pandas as pd
import polars as pl
import plotly.express as px
import streamlit as st

st.set_page_config(layout= 'wide')
st.title('Dedo Gordo backtester')

with open('config.yaml') as file:
    config = yaml.safe_load(file)

Z_SCORE_MAD = st.number_input('Z score mad:', value= config['z_score_mad'])
vwap_exit_window_min = config['exit']['tvwap']['vwap_exit_window_min']
vwap_exit_window_min = st.number_input('vwap exit min:', vwap_exit_window_min)
## To Do Opening vs spot fat fingers!!!!
## BUG Exit price replace median by 5 min vwap after fat finger happens
## TODO add rolling window paramter X CONSIDER Rolling window instead of chunk of hours truncated
# TODO CONSIDER Rolling window instead of chunk of hours truncated
## TODO add minimum size to calc the window IGNORE Z score
## 
## TODO add lead time to stop trading strat last hours to imbal is very risky volatile!!!
## TODO Optimization per country , product???

#NLXBID_2023_2024_opt.parquet FRXBID_2024 BEXBID_2024
selected_columns = ['Sym', 'Price', 'Qty', 'timestamp', 'DeliveryStartTs', 'DeliveryEndTs'] # executiontime
intraday_trades = pl.scan_parquet('data/NLXBID_2023_2024.parquet')# , columns=selected_columns
intraday_trades = intraday_trades.select(selected_columns)
#print(intraday_trades.estimated_size(unit='mb'))

def optimize_data_type(intraday_trades):
    intraday_trades = intraday_trades.with_columns([
        pl.col('Sym').cast(pl.Categorical).alias('Sym'),
        pl.col('Price').cast(pl.Int32).alias('Price'),
        pl.col('Qty').cast(pl.Int16).alias('Qty')])
    #print(intraday_trades.estimated_size(unit='mb'))
    return intraday_trades


intraday_trades = optimize_data_type(intraday_trades)
intraday_trades = intraday_trades.lazy()
# intraday_trades.write_parquet('data/DEXBID_2024_opt.parquet')
# TODO CONSIDER Rolling window instead of chunk of hours truncated
intraday_trades = intraday_trades.with_columns(pl.col("timestamp").dt.truncate("1h").alias("timestamp_truncated"))

## MAD Score
#Modified z-score = 0.6745(xi – x̃) / MAD
## https://medium.com/@pelletierhaden/modified-z-score-a-robust-and-efficient-way-to-detect-outliers-in-python-b8b1bdf02593
## maybe use rolling windows using lead time and opening and closing windows
## create column product to filter and look for the outliers.

# Calculate mean and std deviation for each group
agregations = [pl.col('Price').median().alias('median_price'),
               (pl.col('Price') - pl.col('Price').median()).abs().median().alias('med_abs_dev')]
## Hour based Does not work volume based and chunked !
grouped = intraday_trades.group_by(['Sym', 'timestamp_truncated']).agg(agregations)

# Join the aggregated data back to the original dataframe
intraday_trades = intraday_trades.join(grouped, on=['Sym', 'timestamp_truncated'])

# Calculate Z-score

MAD_Z_score = ((pl.col('Price') - pl.col('median_price')) / pl.col('med_abs_dev')).alias('z_score_mad')
intraday_trades = intraday_trades.with_columns(MAD_Z_score)
## Outlier during Trading sesion - last hour before delivery

SCORE = 'z_score_mad'
outliers = intraday_trades.filter(pl.col(SCORE).abs() > Z_SCORE_MAD)
outliers = outliers.collect()
outliers = outliers.with_columns(pl.when(pl.col(SCORE) < 0)
    .then(1)
    .otherwise(-1)
    .alias("signal")  # Create 'signal' column
)
### generate a signal
outliers = outliers.to_pandas().dropna()
outliers = pl.from_pandas(outliers)

outliers = outliers.filter(pl.col('z_score_mad').is_finite())

# Step 1: Left Join to keep all outlier trades
joined_trades = outliers.join(
    intraday_trades.collect(),
    on="Sym",  # Match trades on symbol
    how="left"  # Keep all outliers even if no intraday match
)


# Step 2: Filter for intraday trades happening **within 5 minutes** after each fat finger event
filtered_trades = joined_trades.filter(
    (pl.col("timestamp_right") > pl.col("timestamp")) &  # Trades happen AFTER fat finger event
    (pl.col("timestamp_right") <= pl.col("timestamp") + pl.duration(minutes= vwap_exit_window_min))  # Within 5 minutes
)

filtered_trades = filtered_trades.with_columns((pl.col("Price_right") * pl.col("Qty_right")).alias("Value"))
vwap_formula = (pl.sum("Value") / pl.sum("Qty")).alias("VWAP")
vwap_df = filtered_trades.group_by( "Sym", "timestamp").agg(vwap_formula)# VWAP formula
vwap_df = vwap_df.rename({"VWAP": "exit_vwap"})
## fill nas
vwap_df = vwap_df.with_columns(pl.when(pl.col("exit_vwap").is_nan()).then(None).otherwise(pl.col("exit_vwap")).alias("exit_vwap"))
vwap_df['exit_vwap'].is_null().sum()/len(vwap_df)
outliers = outliers.join(vwap_df, on = ['Sym', 'timestamp'])

EXIT_PRICE = 'exit_vwap' #'exit_vwap'

outliers = outliers.with_columns((pl.col(EXIT_PRICE) - pl.col('Price')).alias('spread'))


### Calculate Pnl Summary
outliers = outliers.with_columns((pl.col('DeliveryEndTs') - pl.col('DeliveryStartTs')).alias('Product'))
outliers = outliers.with_columns(outliers["Product"].dt.total_minutes())
outliers = outliers.sort(by = ['DeliveryStartTs', 'timestamp'])
outliers = outliers.with_columns((pl.col('spread')*pl.col('signal')*pl.col('Qty')*pl.col('Product')/60).alias('Profit'))#.alias('cumpnl'))
# outliers.plot.line(x= 'DeliveryStartTs', y = 'cumpnl')
outliers = outliers.with_columns(pl.col('Profit').fill_nan(0).cum_sum().alias('cumpnl'))

fig = px.line(outliers, x = 'DeliveryStartTs', y = 'cumpnl', title= 'Cumulative PnL Fat fingers')
fig.show()
# st.plotly_chart(fig)
# cols = ['Sym', 'timestamp', 'Price', 'Qty', 'median_price', 'z_score_mad', 'signal', 'exit_vwap', 'Profit', 'cumpnl']
# st.dataframe(outliers[cols])


