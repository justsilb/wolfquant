"""Entry point: python -m wolfquant

Starts the WolfQuant server with uvicorn.
All configuration via environment variables (see .env.example).
"""

import os
import sys
from pathlib import Path

# Load .env from project root (before any other imports)
try:
    from dotenv import load_dotenv
    dotenv_path = Path(__file__).resolve().parent.parent / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path)
except ImportError:
    pass


def main():
    port = int(os.getenv("WOLFQUANT_PORT", "8080"))
    host = os.getenv("WOLFQUANT_HOST", "0.0.0.0")

    try:
        import uvicorn  # noqa: F401
    except ImportError:
        print("uvicorn not installed. Run: pip install uvicorn")
        sys.exit(1)

    print(f"🐺 WolfQuant → http://{host}:{port}")
    uvicorn.run(
        "wolfquant.server:app",
        host=host,
        port=port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    # Catch Python 3.9 typing compatibility issues before they confuse users
    import warnings
    if sys.version_info < (3, 10):
        warnings.filterwarnings("ignore", category=DeprecationWarning)
    main()
