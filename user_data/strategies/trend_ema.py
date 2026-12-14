import logging
from datetime import datetime, timedelta

import pandas as pd
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.exchange import timeframe_to_minutes
from freqtrade.strategy import IStrategy

logger = logging.getLogger(__name__)

FAST_EMA = 20
SLOW_EMA = 50
TREND_EMA = 200

STOPLOSS = -0.08
RISK_PER_TRADE = 0.01
MAX_STAKE_RATIO = 0.25
KILL_SWITCH_DRAWDOWN = 0.20
STALE_CANDLES = 2

def ema(series: pd.Series, length: int) -> pd.Series:
        return series.ewm(span=length, adjust=False).mean()

def crossed_above(a: pd.Series, b: pd.Series) -> pd.Series:
        return (a > b) & (a.shift(1) <= b.shift(1))

def crossed_below(a: pd.Series, b: pd.Series) -> pd.Series:
        return (a < b) & (a.shift(1) >= b.shift(1))

def risk_based_stake(capital: float, risk_per_trade: float, stoploss: float, max_ratio: float) -> float:
        stake = capital * risk_per_trade / abs(stoploss)
    return min(stake, capital * max_ratio)

def drawdown_from_peak(starting: float, closed_profits: list[float]) -> float:
        equity = peak = starting
    for profit in closed_profits:
        equity += profit
        peak = max(peak, equity)
    return (peak - equity) / peak if peak > 0 else 0.0

def worst_drawdown(starting: float, closed_profits: list[float]) -> float:
        equity = peak = starting
    worst = 0.0
    for profit in closed_profits:
        equity += profit
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak if peak > 0 else 0.0)
    return worst

class TrendEma(IStrategy):
    INTERFACE_VERSION = 3

    timeframe = "1h"
    can_short = False

    startup_candle_count: int = 2 * TREND_EMA

    minimal_roi = {"0": 100}

    stoploss = STOPLOSS
    trailing_stop = False

    use_exit_signal = True
    exit_profit_only = False
    process_only_new_candles = True

    order_types = {
        "entry": "limit",
        "exit": "limit",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }

    @property
    def protections(self):

        return [
            {

                "method": "CooldownPeriod",
                "stop_duration_candles": 2,
            },
            {

                "method": "StoplossGuard",
                "lookback_period_candles": 24,
                "trade_limit": 3,
                "stop_duration_candles": 12,
                "only_per_pair": False,
            },
        ]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema_fast"] = ema(dataframe["close"], FAST_EMA)
        dataframe["ema_slow"] = ema(dataframe["close"], SLOW_EMA)
        dataframe["ema_trend"] = ema(dataframe["close"], TREND_EMA)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            crossed_above(dataframe["ema_fast"], dataframe["ema_slow"])
            & (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "ema_cross_up")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            crossed_below(dataframe["ema_fast"], dataframe["ema_slow"])
            & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "ema_cross_down")
        return dataframe

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:

        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, RISK_PER_TRADE, self.stoploss, MAX_STAKE_RATIO)
        return min(stake, max_stake)

    def kill_switch_active(self) -> bool:
                if not self.config.get("ftlab_research_no_kill_switch", False):
            return True
        runmode = getattr(getattr(self, "dp", None), "runmode", None)
        return getattr(runmode, "value", None) not in ("backtest", "hyperopt")

    def confirm_trade_entry(
        self,
        pair: str,
        order_type: str,
        amount: float,
        rate: float,
        time_in_force: str,
        current_time: datetime,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> bool:

        if self.kill_switch_active():
            closed = sorted(
                Trade.get_trades_proxy(is_open=False), key=lambda t: t.close_date_utc
            )
            drawdown = worst_drawdown(
                self.wallets.get_starting_balance(), [t.close_profit_abs or 0.0 for t in closed]
            )
            if drawdown >= KILL_SWITCH_DRAWDOWN:
                logger.warning(
                    "KILL SWITCH: realized drawdown reached %.1f%% (>= %.0f%%) since the start. Entry on %s refused.",
                    drawdown * 100,
                    KILL_SWITCH_DRAWDOWN * 100,
                    pair,
                )
                return False

        if self.dp.runmode.value in ("live", "dry_run"):
            dataframe, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
            if dataframe.empty:
                logger.warning("No data for %s, entry refused.", pair)
                return False
            max_age = timedelta(minutes=timeframe_to_minutes(self.timeframe) * STALE_CANDLES)
            last_candle = dataframe["date"].iloc[-1].to_pydatetime()
            if current_time - last_candle > max_age:
                logger.warning("Stale data for %s (last candle %s), entry refused.", pair, last_candle)
                return False

        return True

