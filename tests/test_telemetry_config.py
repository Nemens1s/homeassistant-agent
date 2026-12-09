"""Tests for telemetry Settings defaults."""

from app.config import Settings


def test_telemetry_defaults():
    s = Settings(_env_file=None)
    assert s.telemetry_enabled is True
    assert s.telemetry_db_path == "/data/telemetry.sqlite"
