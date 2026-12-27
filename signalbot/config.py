import os
from dataclasses import dataclass
from decimal import Decimal as D


@dataclass(frozen=True)
class Config:
    account_size: D = D(1000)
    risk_pct: D = D(1)
    max_margin_pct: D = D(3)
    max_leverage: D = D(20)
    tp_percent_means: str = "roi"
    tp_split: tuple = (D(25), D(25), D(25), D(25))
    max_open_trades: int = 5
    daily_loss_limit_pct: D = D(5)
    max_sl_distance_pct: D = D(15)
    max_price_gap_pct: D = D(20)
    max_signal_age_sec: int = 180
    entry_expiry_hours: D = D(12)
    poll_seconds: int = 5
    notify: bool = True

    def __post_init__(self):
        if self.tp_percent_means not in ("roi", "move"):
            raise ValueError("TP_PERCENT_MEANS must be roi or move")
        if sum(self.tp_split) != 100 or min(self.tp_split) <= 0:
            raise ValueError("TP_SPLIT must be positive numbers that add up to 100")
        if not 0 < self.risk_pct <= 5:
            raise ValueError("RISK_PCT must be above 0 and at most 5")
        if min(self.account_size, self.max_margin_pct, self.max_leverage,
               self.poll_seconds) <= 0:
            raise ValueError("Sizing values and POLL_SECONDS must be above 0")


def load():
    e = lambda name, default: os.getenv(name) or default
    return Config(
        account_size=D(e("ACCOUNT_SIZE_USDT", "1000")),
        risk_pct=D(e("RISK_PCT", "1")),
        max_margin_pct=D(e("MAX_MARGIN_PCT", "3")),
        max_leverage=D(e("MAX_LEVERAGE", "20")),
        tp_percent_means=e("TP_PERCENT_MEANS", "roi").lower(),
        tp_split=tuple(D(x.strip()) for x in e("TP_SPLIT", "25,25,25,25").split(",")),
        max_open_trades=int(e("MAX_OPEN_TRADES", "5")),
        daily_loss_limit_pct=D(e("DAILY_LOSS_LIMIT_PCT", "5")),
        max_sl_distance_pct=D(e("MAX_SL_DISTANCE_PCT", "15")),
        max_price_gap_pct=D(e("MAX_PRICE_GAP_PCT", "20")),
        max_signal_age_sec=int(e("MAX_SIGNAL_AGE_SEC", "180")),
        entry_expiry_hours=D(e("ENTRY_EXPIRY_HOURS", "12")),
        poll_seconds=int(e("POLL_SECONDS", "5")),
        notify=e("NOTIFY", "true").lower() == "true",
    )
