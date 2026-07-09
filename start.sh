#!/bin/bash
# WolfQuant Server Start — uses venv python
# Sources .env automatically so env vars are available to uvicorn
cd "$(dirname "$0")"
VENV_PYTHON="./venv/bin/python3"
if [ ! -f "$VENV_PYTHON" ]; then
    echo "❌ No venv found at $VENV_PYTHON"
    exit 1
fi
# Load .env into environment (simple key=value parser)
if [ -f .env ]; then
    while IFS='=' read -r key val || [ -n "$key" ]; do
        [[ "$key" =~ ^#.*$ || -z "$key" ]] && continue
        key="${key// /}"
        export "$key=${val//\"/}"
    done < .env
fi
echo "🐺 WolfQuant → http://0.0.0.0:8080   (${WOLFQUANT_TICKERS:-SPY})"
exec "$VENV_PYTHON" -m uvicorn wolfquant.server:app --host 0.0.0.0 --port 8080 --log-level info
