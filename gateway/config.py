import os

BACKEND_URL: str = os.getenv("BACKEND_URL", "http://localhost:8001").rstrip("/")
GATEWAY_PORT: int = int(os.getenv("GATEWAY_PORT", "8000"))
API_KEY_SECRET: str | None = os.getenv("API_KEY_SECRET")  # None = auth disabled (dev mode)
ALLOWED_ORIGINS: list[str] = os.getenv(
    "ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"
).split(",")
