from typing import Dict, List
from app.schemas import AssetInfo
from app.config import settings

ASSET_CATALOG: List[AssetInfo] = [
    AssetInfo(symbol="XAU/USD", twelve_data_symbol="XAU/USD", display_name="GOLD (XAU/USD)", category="PRECIOUS_METALS", pip_precision=2),
    AssetInfo(symbol="XAG/USD", twelve_data_symbol="XAG/USD", display_name="SILVER (XAG/USD)", category="PRECIOUS_METALS", pip_precision=3),
    AssetInfo(symbol="EUR/USD", twelve_data_symbol="EUR/USD", display_name="EUR/USD", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="GBP/USD", twelve_data_symbol="GBP/USD", display_name="GBP/USD", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="USD/JPY", twelve_data_symbol="USD/JPY", display_name="USD/JPY", category="MAJOR_FOREX", pip_precision=3),
    AssetInfo(symbol="USD/CHF", twelve_data_symbol="USD/CHF", display_name="USD/CHF", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="AUD/USD", twelve_data_symbol="AUD/USD", display_name="AUD/USD", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="NZD/USD", twelve_data_symbol="NZD/USD", display_name="NZD/USD", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="USD/CAD", twelve_data_symbol="USD/CAD", display_name="USD/CAD", category="MAJOR_FOREX", pip_precision=5),
    AssetInfo(symbol="EUR/GBP", twelve_data_symbol="EUR/GBP", display_name="EUR/GBP", category="FOREX_CROSSES", pip_precision=5),
    AssetInfo(symbol="EUR/JPY", twelve_data_symbol="EUR/JPY", display_name="EUR/JPY", category="FOREX_CROSSES", pip_precision=3),
    AssetInfo(symbol="GBP/JPY", twelve_data_symbol="GBP/JPY", display_name="GBP/JPY", category="FOREX_CROSSES", pip_precision=3),
    AssetInfo(symbol="GBP/AUD", twelve_data_symbol="GBP/AUD", display_name="GBP/AUD", category="FOREX_CROSSES", pip_precision=5),
    AssetInfo(symbol="EUR/AUD", twelve_data_symbol="EUR/AUD", display_name="EUR/AUD", category="FOREX_CROSSES", pip_precision=5),
    AssetInfo(symbol="BTC/USD", twelve_data_symbol="BTC/USD", display_name="BITCOIN (BTC/USD)", category="CRYPTO", pip_precision=2),
    AssetInfo(symbol="ETH/USD", twelve_data_symbol="ETH/USD", display_name="ETHEREUM (ETH/USD)", category="CRYPTO", pip_precision=2),
    AssetInfo(symbol="LTC/USD", twelve_data_symbol="LTC/USD", display_name="LITECOIN (LTC/USD)", category="CRYPTO", pip_precision=2),
    AssetInfo(symbol="XRP/USD", twelve_data_symbol="XRP/USD", display_name="RIPPLE (XRP/USD)", category="CRYPTO", pip_precision=4),
    AssetInfo(symbol="NDX", twelve_data_symbol="NDX", display_name="NASDAQ 100", category="INDICES", pip_precision=2),
    AssetInfo(symbol="SPX", twelve_data_symbol="SPX", display_name="S&P 500", category="INDICES", pip_precision=2),
    AssetInfo(symbol="DJI", twelve_data_symbol="DJI", display_name="US30 (DOW JONES)", category="INDICES", pip_precision=2),
    AssetInfo(
        symbol="EUR/USD-OTC",
        twelve_data_symbol="",
        display_name="EUR/USD (Quotex OTC)",
        category="OTC",
        is_otc=True,
        pip_precision=5,
        available=bool(settings.authorized_otc_ws_url),
        unavailable_reason=None if settings.authorized_otc_ws_url else "Requires authorized OTC feed (never derived from spot FX)",
    ),
]

ASSETS_BY_SYMBOL: Dict[str, AssetInfo] = {a.symbol: a for a in ASSET_CATALOG}

SUPPORTED_TIMEFRAMES: Dict[str, int] = {
    "M1": 60,
    "M2": 120,
    "M3": 180,
    "M5": 300,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
}
