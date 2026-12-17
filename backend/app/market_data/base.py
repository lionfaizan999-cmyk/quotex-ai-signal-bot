from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Callable, Awaitable, List


@dataclass
class MarketTick:
    symbol: str
    price: float
    timestamp_sec: float
    volume: float = 0.0
    source: str = "twelvedata"
    is_otc: bool = False


@dataclass
class HistoricalBar:
    symbol: str
    timestamp_sec: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


TickCallback = Callable[[MarketTick], Awaitable[None]]


class MarketDataProvider(ABC):
    @abstractmethod
    async def fetch_historical_1m(self, symbol: str, outputsize: int = 500) -> List[HistoricalBar]:
        ...

    @abstractmethod
    async def start_stream(self, symbols: List[str], on_tick: TickCallback) -> None:
        ...

    @abstractmethod
    async def update_subscriptions(self, symbols: List[str]) -> None:
        ...

    @abstractmethod
    async def stop(self) -> None:
        ...

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        ...

    @property
    @abstractmethod
    def latency_ms(self) -> int:
        ...
