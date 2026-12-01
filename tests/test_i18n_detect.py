"""The local language detector (lingua), restricted to the configured languages."""

from app.i18n.detect import LinguaDetector, build_detector


def test_detects_the_household_languages():
    detector = LinguaDetector(["en", "de", "fr"])
    assert detector.detect("turn off the light in the kitchen")[0] == "en"
    assert detector.detect("schalte das Licht in der Küche aus")[0] == "de"
    assert detector.detect("éteins la lumière de la cuisine")[0] == "fr"


def test_only_returns_configured_languages():
    detector = LinguaDetector(["en", "de"])
    language, _confidence = detector.detect("éteins la lumière de la cuisine")
    assert language in ("en", "de")


def test_a_single_language_cannot_be_detected():
    assert LinguaDetector(["en"]).detect("turn off the light") is None


def test_unknown_codes_are_skipped():
    detector = build_detector(["en", "de", "xx"])
    assert detector.detect("schalte das Licht in der Küche aus")[0] == "de"
