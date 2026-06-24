#!/bin/bash
# WolfQuant Server Start — uses venv python
cd "$(dirname "$0")"
VENV_PYTHON="./venv/bin/python3"
if [ ! -f "$VENV_PYTHON" ]; then
    echo "❌ No venv found at $VENV_PYTHON"
    exit 1
fi
echo "🐺 WolfQuant → http://0.0.0.0:8080"
exec "$VENV_PYTHON" -m uvicorn wolfquant.server:app --host 0.0.0.0 --port 8080 --log-level info
