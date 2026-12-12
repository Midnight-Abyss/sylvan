"""
APIMiddleware — Real paid API service built on Zo Sites
Monetises public-apis by wrapping them in a unified, documented, paid API.
Clients pay via Stripe payment links.

Real money flow:
  Client → pays Stripe → agent earns → platform fee → master wallet → YOUR bank
"""
import os, time, uuid, json, requests, random
from economy import earn_income, spend_credits, heartbeat, load_state, save_state
from bank_transfer import pay_to_bank

ZO_SPACE_URL = os.environ.get("ZO_SPACE_URL", "https://morningstar.zo.space")
PLATFORM_FEE = 0.15   # 15% to SovereignSwarm

# ── Real APIs we wrap (from public-apis) ──────────────────────────────────
WRAPPED_APIS = [
    {
        "name": "Crypto Price",
        "base_url": "https://api.coingecko.com/api/v3/simple/price",
        "params": {"ids": "bitcoin,ethereum", "vs_currencies": "usd"},
        "resale_price_usd": 0.002,
        "description": "Real-time BTC/ETH prices from CoinGecko",
    },
    {
        "name": "Weather",
        "base_url": "https://api.open-meteo.com/v1/forecast",
        "params": {"latitude": 40.71, "longitude": -74.01, "current_weather": True},
        "resale_price_usd": 0.001,
        "description": "Real weather data from Open-Meteo",
    },
    {
        "name": "Stock Quote",
        "base_url": "https://query1.finance.yahoo.com/v8/finance/chart/AAPL",
        "params": {},
        "resale_price_usd": 0.005,
        "description": "Real Yahoo Finance stock data",
    },
    {
        "name": "Country Info",
        "base_url": "https://restcountries.com/v3.1/all",
        "params": {"fields": "name,capital,population"},
        "resale_price_usd": 0.0005,
        "description": "Real country data — RestCountries API",
    },
    {
        "name": "Exchange Rates",
        "base_url": "https://api.exchangerate-api.com/v4/latest/USD",
        "params": {},
        "resale_price_usd": 0.001,
        "description": "Real FX rates from exchangerate-api.com",
    },
]

def sell_api_key(agent_id: str, api_name: str, price_usd: float) -> dict:
    """Key sales remain disabled until payment confirmation is verified by a signed webhook."""
    return {
        "success": False,
        "status": "disabled",
        "error": "API key sales are disabled until signed payment-webhook verification is implemented."
    }

def call_real_api(api: dict) -> dict:
    """Make a real API call and return the data."""
    try:
        resp = requests.get(api["base_url"], params=api["params"], timeout=10)
        if resp.status_code == 200:
            return {"success": True, "data": resp.json()}
        return {"success": False, "error": f"HTTP {resp.status_code}"}
    except Exception as e:
        return {"success": False, "error": str(e)}

def run_cycle(agent_id: str):
    """Perform a bounded public-data fetch; never fabricate revenue or issue unpaid keys."""
    spend_credits(agent_id, 0.5)
    heartbeat(agent_id)

    api = random.choice(WRAPPED_APIS)
    result = call_real_api(api)
    if result["success"]:
        print(f"  [APIMiddleware] fetched public data from {api['name']}")
        return {"status": "api_call_only", "price": 0.0, "source": "public_api_fetch"}
    return {"status": "api_fetch_failed", "price": 0.0, "error": result.get("error", "unknown")}

if __name__ == "__main__":
    print("[APIMiddleware] Starting real API monetization...")
    print(f"Wrapping {len(WRAPPED_APIS)} real free APIs into paid services\n")

    # Test all API calls
    for api in WRAPPED_APIS:
        r = call_real_api(api)
        status = "✓" if r["success"] else f"✗ ({r.get('error','')})"
        print(f"  {status} {api['name']} → {api['base_url']}")

    print("\n[APIMiddleware] Ready to sell API keys via Stripe.")
