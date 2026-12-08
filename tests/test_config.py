from __future__ import annotations

import pytest

import config


def test_valid_settings(monkeypatch, tmp_path):
    monkeypatch.setenv("TRANSCRIBER_DEVICE", "auto")
    monkeypatch.setenv("TRANSCRIBER_BACKEND", "local")
    monkeypatch.setenv("TRANSCRIBER_AUTH_TOKEN", "secret")
    monkeypatch.setenv("TRANSCRIBER_DB", str(tmp_path / "x.db"))
    settings = config.load_settings()
    assert settings.device == "auto"
    assert settings.auth_token == "secret"
    assert settings.db_path == tmp_path / "x.db"


def test_invalid_device_fails_at_startup(monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_DEVICE", "tpu")
    with pytest.raises(ValueError, match="TRANSCRIBER_DEVICE"):
        config.load_settings()


def test_cloud_backend_is_rejected(monkeypatch):
    monkeypatch.setenv("TRANSCRIBER_BACKEND", "cloud")
    with pytest.raises(ValueError, match="not supported"):
        config.load_settings()
