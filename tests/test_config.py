from __future__ import annotations

import os

from app.config import load_env_file


def test_env_file_parsing(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("# comment\nFOO_A=plain\nFOO_B='quoted $value'\nFOO_C=\"dq\"\nFOO_D=val # inline\nFOO_E=keep\n\nbad line\n")
    for k in "ABCDE":
        monkeypatch.delenv(f"FOO_{k}", raising=False)
    monkeypatch.setenv("FOO_E", "from-real-env")
    assert load_env_file(f) is True
    got = {k: os.environ[f"FOO_{k}"] for k in "ABCDE"}
    assert got == {"A": "plain", "B": "quoted $value", "C": "dq", "D": "val", "E": "from-real-env"}
    for k in "ABCD":
        monkeypatch.delenv(f"FOO_{k}", raising=False)


def test_missing_env_file_is_fine(tmp_path):
    assert load_env_file(tmp_path / "nope.env") is False


def test_unknown_timezone_falls_back_to_utc():
    from datetime import timezone
    from app.config import Config
    assert Config(timezone="Not/AZone").tzinfo is timezone.utc
    assert str(Config(timezone="Asia/Kolkata").tzinfo) in {"Asia/Kolkata"}


def test_validate_rejects_the_env_example_placeholder_secrets_even_though_they_are_long_enough():
    """change-me-32+chars is 19 chars - long enough to pass a bare length check - so validate() must also reject the
    literal placeholder, or someone who copies .env.example without editing it deploys with a known, public 'secret'."""
    from app.config import Config
    import pytest
    cfg = Config(secret_key="change-me-32+chars", internal_api_key="change-me-32+chars", admin_password="change-me-long-password")
    assert len(cfg.secret_key) >= 16 and len(cfg.internal_api_key) >= 16  # the length check alone would have let this through
    with pytest.raises(RuntimeError) as e:
        cfg.validate()
    assert "SECRET_KEY" in str(e.value) and "placeholder" in str(e.value)
    assert "INTERNAL_API_KEY" in str(e.value) and "ADMIN_PASSWORD" in str(e.value)


def test_validate_accepts_real_looking_secrets():
    from app.config import Config
    cfg = Config(secret_key="a" * 32, internal_api_key="b" * 32, admin_password="a-real-password-123")
    cfg.validate()  # must not raise
