"""Configuration loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def load_dotenv(path: str) -> None:
    if not path or not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


TELEGRAM_TOKEN_NAME = "توكن بوت تليجرام سند"


@dataclass
class Config:
    # Telegram
    bot_token: str = ""
    allowed_chat_ids: set = field(default_factory=set)
    # LLM
    llm_provider: str = "gemini"          # gemini | groq | openrouter | openai-compatible | pollinations | scripted
    llm_model: str = "gemini-4-hydrogen"
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_temperature: float = 0.25
    # Agent limits
    max_steps: int = 14
    tool_timeout: int = 120
    max_observation_chars: int = 4000
    allow_shell: bool = True
    allow_browser: bool = True
    # Storage
    data_dir: str = "data"
    sandbox_root: str = ""                # defaults to <data_dir>/sandbox
    # Web server (Render/HF need an open port on free plans)
    port: int = 8080
    public_url: str = "https://sand-agent.onrender.com"
    store_repo: str = ""
    github_token: str = ""
    vault_key: str = ""

    @classmethod
    def from_env(cls, env_file: str = "") -> "Config":
        if env_file:
            load_dotenv(env_file)
        elif os.path.exists(".env"):
            load_dotenv(".env")
        data_dir = os.environ.get("DATA_DIR", "data")
        cfg = cls(
            bot_token=os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(),
            llm_provider=os.environ.get("LLM_PROVIDER", "gemini").strip().lower(),
            llm_model=os.environ.get("LLM_MODEL", "").strip() or cls.llm_model,
            llm_api_key=os.environ.get("LLM_API_KEY", "").strip(),
            llm_base_url=os.environ.get("LLM_BASE_URL", "").strip(),
            llm_temperature=float(os.environ.get("LLM_TEMPERATURE", "0.25") or 0.25),
            max_steps=_env_int("MAX_STEPS", 14),
            tool_timeout=_env_int("TOOL_TIMEOUT", 120),
            max_observation_chars=_env_int("MAX_OBSERVATION_CHARS", 4000),
            allow_shell=_env_bool("ALLOW_SHELL", True),
            allow_browser=_env_bool("ALLOW_BROWSER", True),
            data_dir=data_dir,
            port=_env_int("PORT", 8080),
            public_url=os.environ.get("PUBLIC_URL", "").strip() or "https://sand-agent.onrender.com",
            store_repo=os.environ.get("STORE_REPO", "").strip(),
            github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
            vault_key=os.environ.get("VAULT_KEY", "").strip(),
        )
        # bot_token_from_vault: if no env token, read the token the owner pasted
        # into Sand's own vault page (/secret). Never logged, never returned.
        if not cfg.bot_token:
            try:
                from .vault import Vault
                _v = Vault(data_dir)
                for _item in _v.list():
                    if _item.get("name") == TELEGRAM_TOKEN_NAME:
                        cfg.bot_token = (_v.fill_value(TELEGRAM_TOKEN_NAME) or "").strip()
                        break
            except Exception:
                pass
        raw_ids = os.environ.get("ALLOWED_CHAT_IDS", "").strip()
        cfg.allowed_chat_ids = {int(x) for x in raw_ids.replace(" ", "").split(",") if x}
        cfg.sandbox_root = os.environ.get("SANDBOX_ROOT", "").strip() or os.path.join(data_dir, "sandbox")
        return cfg

    def describe(self) -> str:
        return (f"provider={self.llm_provider} model={self.llm_model} "
                f"max_steps={self.max_steps} sandbox={self.sandbox_root} "
                f"allowlist={len(self.allowed_chat_ids)}")
