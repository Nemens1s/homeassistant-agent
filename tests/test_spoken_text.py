from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

from app.api.spoken import to_spoken_text
from app.config import Settings
from app.degraded import Reply
from app.main import create_app
from tests.test_i18n_endpoints import MT, FakeMT, _adapter


def test_plain_text_is_unchanged():
    assert to_spoken_text("The kitchen light is on.") == "The kitchen light is on."


def test_emphasis_and_code_are_removed():
    text = "The **kitchen** light is *on* and `sensor_x` reads __21__ °C, ~~not~~ fine."
    assert to_spoken_text(text) == "The kitchen light is on and sensor_x reads 21 °C, not fine."


def test_snake_case_and_arithmetic_stars_survive():
    assert to_spoken_text("living_room_lamp is 2 * 3 watts") == "living_room_lamp is 2 * 3 watts"


def test_heading_and_bullets_become_sentences():
    text = "## Living room\n\n- Lamp: on\n- TV: off\n* Fan: off"
    assert to_spoken_text(text) == "Living room. Lamp: on. TV: off. Fan: off"


def test_numbered_list_and_blockquote():
    text = "> Note\n1. Close the window\n2) Lock the door."
    assert to_spoken_text(text) == "Note. Close the window. Lock the door."


def test_links_images_rules_and_fences():
    text = "See [the docs](http://x/y) ![a chart](c.png)\n---\n```\nlights on\n```"
    assert to_spoken_text(text) == "See the docs a chart. lights on"


def test_table_becomes_rows():
    text = "| Room | Temp |\n|---|:---:|\n| Kitchen | 21 |\n| Hall | 19 |"
    assert to_spoken_text(text) == "Room, Temp. Kitchen, 21. Hall, 19"


def test_existing_punctuation_is_kept():
    assert to_spoken_text("Yes!\nAll good?\nDone") == "Yes! All good? Done"


def _settings():
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
    )


class _MarkdownAgent:
    async def ainvoke(self, payload, config=None):
        return {"messages": [AIMessage(content="**Lamp** is on.\n- TV: off")]}


def _reply(channel):
    with TestClient(create_app(_settings())) as client:
        client.portal.call(client.app.state.llm_health.stop)
        client.app.state.agent = _MarkdownAgent()
        body = {"message": "what is on?"}
        if channel is not None:
            body["channel"] = channel
        return client.post("/api/chat", json=body).json()["reply"]


def test_assist_reply_is_stripped():
    assert _reply("assist") == "Lamp is on. TV: off"


def test_other_replies_keep_markdown():
    assert _reply("ui") == "**Lamp** is on.\n- TV: off"
    assert _reply(None) == "**Lamp** is on.\n- TV: off"


class _MarkdownRouter:
    async def handle(self, message, thread_id, english=None):
        return Reply("**Commands:**\n- /status")


def test_assist_command_reply_is_stripped():
    with TestClient(create_app(_settings())) as client:
        client.portal.call(client.app.state.llm_health.stop)
        client.app.state.router = _MarkdownRouter()
        body = client.post("/api/chat", json={"message": "/help", "channel": "assist"}).json()
        assert body["reply"] == "Commands: /status"


def test_unclosed_markers_are_removed():
    assert to_spoken_text("**Kitchen: 21°C") == "Kitchen: 21°C"
    assert to_spoken_text("Temp *rising") == "Temp rising"
    assert to_spoken_text("## Status ##") == "Status"
    assert to_spoken_text("Use `the switch") == "Use the switch"


def test_code_span_text_is_kept_verbatim():
    assert to_spoken_text("Use `__init__` now") == "Use __init__ now"


def test_markup_only_reply_is_never_empty():
    assert to_spoken_text("---") == "---"
    assert to_spoken_text("```\n```") == "```\n```"


class _RecordingOverlay:
    def __init__(self):
        self.records = []

    def record(self, thread_id, **fields):
        self.records.append(fields)


def test_spoken_reply_keeps_model_text_for_overlay():
    mt = FakeMT([MT("what is on?", "de"), MT("Lampe ist an. TV: aus", "en")])
    overlay = _RecordingOverlay()
    with TestClient(create_app(_settings())) as client:
        client.portal.call(client.app.state.llm_health.stop)
        client.app.state.agent = _MarkdownAgent()
        client.app.state.language = _adapter(mt, None)
        client.app.state.lang_overlay = overlay
        body = client.post(
            "/api/chat", json={"message": "Was ist im Wohnzimmer an?", "channel": "assist"}
        ).json()
    assert mt.calls[-1]["text"] == "Lamp is on. TV: off"
    assert body["reply"] == "Lampe ist an. TV: aus"
    assert body["reply_en"] == "Lamp is on. TV: off"
    assert overlay.records[0]["reply_en"] == "**Lamp** is on.\n- TV: off"
