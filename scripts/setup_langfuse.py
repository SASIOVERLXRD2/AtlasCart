"""Generate local Langfuse credentials without replacing existing configuration."""

import os
from pathlib import Path
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.integrations import ROOT, load_dotenv


def main():
    settings_file = ROOT / ".env.langfuse"
    if not settings_file.exists():
        settings = {key: secrets.token_hex(32) for key in (
            "LANGFUSE_DB_PASSWORD", "LANGFUSE_SALT", "LANGFUSE_ENCRYPTION_KEY",
            "LANGFUSE_CLICKHOUSE_PASSWORD", "LANGFUSE_REDIS_PASSWORD",
            "LANGFUSE_MINIO_PASSWORD", "LANGFUSE_NEXTAUTH_SECRET",
        )}
        settings.update(
            LANGFUSE_INIT_PROJECT_PUBLIC_KEY="pk-lf-" + secrets.token_hex(16),
            LANGFUSE_INIT_PROJECT_SECRET_KEY="sk-lf-" + secrets.token_hex(32),
            LANGFUSE_INIT_USER_EMAIL="admin@atlascart.local",
            LANGFUSE_INIT_USER_PASSWORD=secrets.token_urlsafe(24),
        )
        with os.fdopen(os.open(settings_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
            stream.write("".join(f"{key}={value}\n" for key, value in settings.items()))
    load_dotenv(settings_file)
    app_settings = {
        "LANGFUSE_TRACING_ENABLED": "true",
        "LANGFUSE_BASE_URL": "http://localhost:3000",
        "LANGFUSE_PUBLIC_KEY": os.environ["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"],
        "LANGFUSE_SECRET_KEY": os.environ["LANGFUSE_INIT_PROJECT_SECRET_KEY"],
        "LANGFUSE_TRACING_ENVIRONMENT": "development",
        "LANGFUSE_CAPTURE_CONTENT": "false",
    }
    env_file = ROOT / ".env"
    existing = env_file.read_text(encoding="utf-8") if env_file.exists() else ""
    configured_keys = {line.split("=", 1)[0].strip() for line in existing.splitlines() if "=" in line}
    additions = {key: value for key, value in app_settings.items() if key not in configured_keys}
    if additions:
        with os.fdopen(os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as stream:
            stream.write("\n" + "".join(f"{key}={value}\n" for key, value in additions.items()))
    print("Local credentials: .env.langfuse (existing values preserved)")
    print("Start: docker compose --env-file .env.langfuse -f compose.langfuse.yml up -d")
    print("Langfuse: http://localhost:3000; login details are in .env.langfuse")


if __name__ == "__main__":
    main()
