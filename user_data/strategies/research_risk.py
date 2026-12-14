from datetime import datetime

from trend_ema import MAX_STAKE_RATIO, STOPLOSS, TrendEma, risk_based_stake

RESEARCH_RISK_PER_TRADE = 0.02
RESEARCH_MAX_STAKE_RATIO = 0.50

class TrendEmaRisk2(TrendEma):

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
        stake = risk_based_stake(capital, RESEARCH_RISK_PER_TRADE, STOPLOSS, RESEARCH_MAX_STAKE_RATIO)
        return min(stake, max_stake)

    def confirm_trade_entry(self, pair: str, *args, **kwargs) -> bool:
        runmode = getattr(getattr(getattr(self, "dp", None), "runmode", None), "value", None)
        if runmode not in ("backtest", "hyperopt"):
            return False
        return super().confirm_trade_entry(pair, *args, **kwargs)

assert MAX_STAKE_RATIO <= 0.25

