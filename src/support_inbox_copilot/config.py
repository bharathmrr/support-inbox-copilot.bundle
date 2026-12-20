"""Runtime configuration, read from environment variables (and an optional .env file).

No third-party dependency is used for .env parsing: the file format supported
is the common ``KEY=value`` subset, one entry per line, ``#`` for comments.
Values already present in the process environment always win, so secrets can
be injected by the shell or a container runtime without touching files.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    env_path = Path(path)
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_reference_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:  # fail fast on a misconfigured deployment
        raise ValueError(
            f"SIC_REFERENCE_TIME is not a valid ISO-8601 timestamp: {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        raise ValueError("SIC_REFERENCE_TIME must include a timezone offset, e.g. +00:00")
    return parsed


@dataclass(frozen=True)
class Settings:
    inbox_path: Path = Path("data/client-inbox.json")
    tickets_path: Path = Path("data/service-tickets.csv")
    output_dir: Path = Path("output")
    reference_time: datetime | None = None
    company_name: str = "Brightline Home"
    support_team_name: str = "Brightline Home Support Team"
    host: str = "127.0.0.1"
    port: int = 8000
    llm_provider: str = "none"
    llm_model: str = "claude-sonnet-5-5"
    llm_timeout_seconds: float = 20.0
    anthropic_api_key: str | None = None

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> Settings:
        if env_file:
            load_dotenv(env_file)
        env = os.environ
        return cls(
            inbox_path=Path(env.get("SIC_INBOX_PATH", cls.inbox_path)),
            tickets_path=Path(env.get("SIC_TICKETS_PATH", cls.tickets_path)),
            output_dir=Path(env.get("SIC_OUTPUT_DIR", cls.output_dir)),
            reference_time=_parse_reference_time(env.get("SIC_REFERENCE_TIME")),
            company_name=env.get("SIC_COMPANY_NAME", cls.company_name),
            support_team_name=env.get("SIC_SUPPORT_TEAM_NAME", cls.support_team_name),
            host=env.get("SIC_HOST", cls.host),
            port=int(env.get("SIC_PORT", cls.port)),
            llm_provider=env.get("SIC_LLM_PROVIDER", cls.llm_provider).strip().lower(),
            llm_model=env.get("SIC_LLM_MODEL", cls.llm_model),
            llm_timeout_seconds=float(env.get("SIC_LLM_TIMEOUT_SECONDS", cls.llm_timeout_seconds)),
            anthropic_api_key=env.get("ANTHROPIC_API_KEY") or None,
        )

    @property
    def llm_enabled(self) -> bool:
        return self.llm_provider == "anthropic" and bool(self.anthropic_api_key)
