"""The local language detector (lingua), restricted to the configured languages."""

from app.i18n.detect import LinguaDetector, build_detector


def test_detects_the_household_languages():
    detector = LinguaDetector(["en", "ru", "et"])
    assert detector.detect("turn off the light in the kitchen")[0] == "en"
    assert detector.detect("выключи свет на кухне")[0] == "ru"
    assert detector.detect("lülita köögis tuli välja")[0] == "et"


def test_only_returns_configured_languages():
    detector = LinguaDetector(["en", "ru"])
    language, _confidence = detector.detect("lülita köögis tuli välja")
    assert language in ("en", "ru")


def test_a_single_language_cannot_be_detected():
    assert LinguaDetector(["en"]).detect("turn off the light") is None


def test_unknown_codes_are_skipped():
    detector = build_detector(["en", "ru", "xx"])
    assert detector.detect("выключи свет на кухне")[0] == "ru"
