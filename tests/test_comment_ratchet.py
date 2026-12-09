import importlib.util
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "comments.py"


def _load():
    spec = importlib.util.spec_from_file_location("comment_ratchet", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_new_comments():
    problems = _load().violations()
    assert problems == [], "\n".join(problems)


def test_pragmas_are_not_comments():
    module = _load()
    assert module.is_pragma_only("# noqa: E402")
    assert module.is_pragma_only("# type: ignore[valid-type]")
    assert module.is_pragma_only("# pragma: no cover")
    assert not module.is_pragma_only("# pragma: no cover — because reasons")
    assert not module.is_pragma_only("# fetch the state")
