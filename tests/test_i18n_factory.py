"""Config flag and adapter construction."""

from app.config import Settings
from app.i18n import build_language_adapter
from app.i18n.adapter import LanguageAdapter, NoopLanguageAdapter


def test_language_layer_defaults_are_off_and_safe():
    s = Settings(_env_file=None)
    assert s.language_layer_enabled is False
    assert s.languages == ["en"]
    assert s.default_language == "en"
    assert s.min_confidence == 0.5
    assert s.lang_mt_timeout_s == 3.0
    assert not hasattr(s, "glossary_path")


def test_disabled_settings_build_a_noop_adapter():
    adapter = build_language_adapter(Settings(_env_file=None))
    assert isinstance(adapter, NoopLanguageAdapter)
    assert adapter.enabled is False


def test_enabled_settings_build_a_real_adapter():
    s = Settings(
        _env_file=None,
        language_layer_enabled=True,
        lang_mt_url="http://mt.test:10100",
    )
    adapter = build_language_adapter(s)
    assert isinstance(adapter, LanguageAdapter)
    assert adapter.enabled is True


async def test_adapter_starts_empty_and_fills_after_a_refresh():
    from app.i18n.glossary_source import load_glossary

    class WS:
        connected = False

        async def request_cached(self, msg_type, ttl=60.0):
            if msg_type == "config/area_registry/list":
                return [{"area_id": "living_room", "name": "Living room", "aliases": []}]
            return []

        async def request(self, msg_type, **payload):
            return {}

    class Rest:
        async def list_states(self):
            return []

    s = Settings(_env_file=None, language_layer_enabled=True, languages=["en", "de"])
    adapter = build_language_adapter(s)
    assert len(adapter.glossary) == 0

    ws = WS()
    assert await load_glossary(ws, Rest(), s.languages) is None  # WS not ready
    ws.connected = True
    adapter.set_glossary(await load_glossary(ws, Rest(), s.languages))
    assert adapter.glossary.protect("the living room").hits == ["living_room"]


def test_enabled_layer_with_only_english_warns(caplog):
    s = Settings(_env_file=None, language_layer_enabled=True)
    with caplog.at_level("WARNING", logger="agent.i18n"):
        build_language_adapter(s)
    assert "nothing will be translated" in caplog.text


def test_a_leftover_glossary_file_is_reported(tmp_path, monkeypatch, caplog):
    import app.i18n as i18n

    old = tmp_path / "glossary.yaml"
    old.write_text("- id: x\n  en: x\n", encoding="utf-8")
    monkeypatch.setattr(i18n, "LEGACY_GLOSSARY_PATH", str(old))
    with caplog.at_level("WARNING", logger="agent.i18n"):
        build_language_adapter(Settings(_env_file=None, language_layer_enabled=True))
    assert "no longer read" in caplog.text
