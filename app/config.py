import os
from pathlib import Path
from dotenv import load_dotenv

# Search for .env in current directory and subdirectories
env_candidates = [
    Path(".env"),
    Path("assistant/.env"),
    Path(__file__).resolve().parent.parent / ".env",
    Path(__file__).resolve().parent.parent / "assistant" / ".env",
]

for candidate in env_candidates:
    if candidate.exists():
        load_dotenv(dotenv_path=candidate, override=True)

class Settings:
    # Groq Settings
    GROQ_API_KEY: str = (
        os.getenv("GROQ_API_KEY")
        or os.getenv("groq_key")
        or ""
    )
    GROQ_MODEL: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    FALLBACK_MODEL: str = os.getenv("FALLBACK_MODEL", "openai/gpt-oss-20b")

    # Assistant Personality
    ASSISTANT_NAME: str = os.getenv("ASSISTANT_NAME", "OpenClaw AI Assistant")
    ASSISTANT_OWNER: str = os.getenv("ASSISTANT_OWNER", "Ahmed")
    TIMEZONE: str = os.getenv("TIMEZONE", "Asia/Karachi")

    # Server Settings (0.0.0.0 allows connection via localhost, 127.0.0.1, or network IP)
    HOST: str = os.getenv("HOST", "0.0.0.0")
    PORT: int = int(os.getenv("PORT", "8080"))

    # WhatsApp Settings
    WHATSAPP_PHONE_NUMBER: str = os.getenv("WHATSAPP_PHONE_NUMBER", "")
    WHATSAPP_WEBHOOK_VERIFY_TOKEN: str = os.getenv("WHATSAPP_WEBHOOK_VERIFY_TOKEN", "openclaw_secret_verify_token_2026")
    WHATSAPP_OWNER_ID: str = os.getenv("WHATSAPP_OWNER_ID", "")
    NOTIFY_SECRET: str = os.getenv("NOTIFY_SECRET", "")

    # OpenClaw Settings
    OPENCLAW_CONFIG_PATH: str = os.getenv("OPENCLAW_CONFIG_PATH", "openclaw.json")
    OPENCLAW_GATEWAY_PORT: int = int(os.getenv("OPENCLAW_GATEWAY_PORT", "18789"))
    DATA_DIR: Path = Path(__file__).resolve().parent.parent / "data"

settings = Settings()
settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
