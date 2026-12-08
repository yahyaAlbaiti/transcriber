"""Central runtime configuration and startup validation.

Every environment knob is read and validated here once, so a misconfiguration
fails at process start instead of halfway through a Job. Modules import the
validated `settings` object instead of calling `os.getenv` themselves.

Environment:
  TRANSCRIBER_WHISPER_MODEL  Whisper size (default `small`)
  TRANSCRIBER_LLM_MODEL      Ollama model for polish/structure/derived passes
  TRANSCRIBER_DEVICE         `cpu` | `cuda` | `auto` (default `cpu`)
  TRANSCRIBER_AUTH_TOKEN     optional bearer token; unset = localhost-only
  TRANSCRIBER_DB             SQLite history path (default `transcriber.db`)
  TRANSCRIBER_BACKEND        only `local` is implemented; cloud is absent
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

VALID_DEVICES = ("cpu", "cuda", "auto")
VALID_BACKENDS = ("local",)


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None else value.strip()


@dataclass
class Settings:
    whisper_model: str
    llm_model: str
    device: str
    auth_token: str
    db_path: Path
    backend: str


def load_settings() -> Settings:
    device = _env("TRANSCRIBER_DEVICE", "cpu").lower()
    if device not in VALID_DEVICES:
        raise ValueError(
            f"TRANSCRIBER_DEVICE={device!r} is invalid; "
            f"expected one of {', '.join(VALID_DEVICES)}")

    backend = _env("TRANSCRIBER_BACKEND", "local").lower()
    if backend not in VALID_BACKENDS:
        raise ValueError(
            f"TRANSCRIBER_BACKEND={backend!r} is not supported in this build; "
            "only local inference is implemented")

    db_path = Path(_env("TRANSCRIBER_DB", str(BASE_DIR / "transcriber.db")))

    return Settings(
        whisper_model=_env("TRANSCRIBER_WHISPER_MODEL", "small"),
        llm_model=_env("TRANSCRIBER_LLM_MODEL", "qwen2.5:3b"),
        device=device,
        auth_token=_env("TRANSCRIBER_AUTH_TOKEN", ""),
        db_path=db_path,
        backend=backend,
    )


settings = load_settings()
