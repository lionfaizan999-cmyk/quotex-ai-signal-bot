Quotex AI Signal Engine (Gold Only - XAU/USD)

A real-time automated trading signal engine built strictly for Gold (XAU/USD) with live WebSocket streaming, timeframe filtering (M1, M3, M5, ALL), and weekend market-close safeguards.

Live Links

Frontend (Vercel): https://quotex-ai-signal-olux1cigy-vercel-abc4.vercel.app/

Backend API (Render): https://quotex-ai-signal-bot-yjtp.onrender.com

Backend Swagger Docs: https://quotex-ai-signal-bot-yjtp.onrender.com/docs

Health Check: https://quotex-ai-signal-bot-yjtp.onrender.com/api/health

Features

Gold-Only Focus: Strictly monitors XAU/USD to save API quota and reduce noise.

Real-Time Updates: Connects via WebSocket (/ws/signals) with automatic fallback to polling (/api/signals/active).

Timeframe Filtering: Filter live signals by 1 Minute (M1), 3 Minutes (M3), 5 Minutes (M5), or All Timeframes.

Smart Safeguards: Includes weekend market-close detection and TwelveData rate-limit (401/429) cooldown protection.

Auto-Expiry: Expired signals are automatically hidden from the dashboard.

