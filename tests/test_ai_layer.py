"""AI layer: a bad answer or a stuck request from the AI service never crashes the run, hangs
forever or wastes tokens, and edit_plan.json is never half-written. No SDK, no network."""
import json
import sys
import types as pytypes
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    from google import genai  # noqa: F401
except ImportError:  # google-genai is not installed here: a stand-in so the provider imports
    _google, _genai = pytypes.ModuleType("google"), pytypes.ModuleType("google.genai")
    _genai.types, _genai.Client = MagicMock(), MagicMock()
    _google.genai = _genai
    sys.modules.update({"google": _google, "google.genai": _genai,
                        "google.genai.types": _genai.types})
import providers  # noqa: E402
from blocks import ai_director  # noqa: E402
from providers import gemini_provider as gp  # noqa: E402


# ------------------------------------------------------------------ provider fakes ----------
class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code} {msg}")
        self.code = code


class Resp:
    def __init__(self, text):
        self.text = text
        self.candidates = []


class Client:
    """One key's client: `answer` is returned by generate_content, or raised if an exception."""

    def __init__(self, answer=None):
        self.answer, self.calls = answer, 0
        self.files = MagicMock()

    @property
    def models(self):
        return self

    def generate_content(self, **kw):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setattr(gp, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(gp.time, "sleep", lambda s: None)
    monkeypatch.setenv("GEMINI_API_KEYS", "fake-key-one,fake-key-two")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    return gp.GeminiProvider()


GOOD = Resp(json.dumps({"tags": ["sunset", "İskele"], "visual_summary": "gün batımı", "flags": []}))
BAD_KEY = ApiError(400, "INVALID_ARGUMENT. API key not valid. Please pass a valid API key.")


def test_invalid_key_moves_on_to_the_next_key(provider, tmp_path):
    proxy = tmp_path / "p.mp4"
    proxy.write_bytes(b"x")
    provider._clients = {0: Client(BAD_KEY), 1: Client(GOOD)}
    assert provider.analyze_clip(proxy)["tags"] == ["sunset", "iskele"]
    assert provider._idx == 1


def test_every_key_invalid_raises_the_last_error_not_a_quota_error(provider):
    denied = ApiError(403, "PERMISSION_DENIED. Permission denied on resource project.")
    provider._clients = {0: Client(BAD_KEY), 1: Client(denied)}
    with pytest.raises(ApiError) as e:
        provider.client.models.generate_content(model="m", contents="hi")
    assert "PERMISSION_DENIED" in str(e.value) and "quota" not in str(e.value).lower()


def test_dead_key_plus_rate_limited_key_is_still_a_quota_error(provider):
    provider._clients = {0: Client(BAD_KEY), 1: Client(ApiError(429, "RESOURCE_EXHAUSTED"))}
    with pytest.raises(RuntimeError, match="quota"):  # media_tagger stops once, resumable
        provider.client.models.generate_content(model="m", contents="hi")


def test_plain_bad_request_does_not_try_other_keys(provider):
    provider._clients = {0: Client(ApiError(400, "INVALID_ARGUMENT. Bad schema.")), 1: Client(GOOD)}
    with pytest.raises(ApiError):
        provider.client.models.generate_content(model="m", contents="hi")
    assert provider._clients[1].calls == 0


def test_empty_tagging_answer_is_a_clear_failure(provider, tmp_path):
    proxy = tmp_path / "p.mp4"
    proxy.write_bytes(b"x")
    provider._clients = {0: Client(Resp(None)), 1: Client(Resp(None))}
    with pytest.raises(RuntimeError, match="empty answer") as e:
        provider.analyze_clip(proxy)
    assert "quota" not in str(e.value).lower()  # media_tagger would stop the whole run


def test_upload_stuck_in_processing_times_out(provider, tmp_path, monkeypatch):
    proxy = tmp_path / "p.mp4"
    proxy.write_bytes(b"x")
    monkeypatch.setattr(gp, "INLINE_LIMIT", 0)
    monkeypatch.setattr(gp, "UPLOAD_PROCESSING_TIMEOUT_S", 0)
    stuck = MagicMock()
    stuck.state.name, stuck.name = "PROCESSING", "files/abc"
    client = Client(GOOD)
    client.files.upload.return_value = stuck
    polls = []

    def get(name):
        polls.append(name)
        if len(polls) > 50:  # the old code never stops: fail instead of hanging the test run
            raise AssertionError("still polling a stuck upload")
        return stuck
    client.files.get.side_effect = get
    provider._clients = {0: client}
    with pytest.raises(RuntimeError, match="timed out"):
        provider.analyze_clip(proxy)
    assert client.files.upload.call_count == 1  # not re-uploaded as a "temporary" error
    client.files.delete.assert_called_once_with(name="files/abc")
    assert client.calls == 0


# ------------------------------------------------------------------ ai_director -------------
INDEX = {"clips": {f"clip{i}": {"duration": 20.0, "tags": ["road"], "flags": [],
                                "visual_summary": f"yol {i}"} for i in range(3)}}


def _run(tmp_path, monkeypatch, plan):
    class Provider:
        last_plan_info = {"model": "fake"}

        def generate_edit_plan(self, summary, mode, constraints):
            return plan
    monkeypatch.setattr(providers, "get_provider", lambda settings: Provider())
    monkeypatch.chdir(tmp_path)
    ai_director.run({}, {"id": "test"}, tmp_path, tmp_path, json.loads(json.dumps(INDEX)))
    return json.loads((tmp_path / "edit_plan.json").read_text(encoding="utf-8"))


def _scene(cid, start, end):
    return {"clip_id": cid, "start": start, "end": end, "role": "b_roll", "reason": "r"}


def test_valid_ai_plan_is_used(tmp_path, monkeypatch):
    plan = _run(tmp_path, monkeypatch, {"chapters": [{"title": "T", "scenes": [
        _scene("clip0", 0, 8), _scene("clip1", 0, 8)]}]})
    assert plan["source"] == "ai"


def test_malformed_ai_plan_falls_back_instead_of_crashing(tmp_path, monkeypatch):
    plan = _run(tmp_path, monkeypatch, {"chapters": [
        {"title": "T", "scenes": [_scene("clip0", None, 8)]}, "not a chapter"]})
    assert plan["source"] == "fallback"
    assert "could not be read" in plan["fallback_reason"]


def test_dropped_ai_scenes_are_reported(tmp_path, monkeypatch, capsys):
    _run(tmp_path, monkeypatch, {"chapters": [{"title": "T", "scenes": [
        _scene("clip0", 0, 8), _scene("no_such_clip", 0, 8), _scene("clip0", 2, 6)]}]})
    assert "2 of 3 AI scene(s) dropped" in capsys.readouterr().out


def test_edit_plan_is_written_atomically(tmp_path, monkeypatch):
    (tmp_path / "edit_plan.json").write_text('{"old": true}', encoding="utf-8")
    real, seen = ai_director.os.replace, []

    def replace(src, dst):  # at the moment of the swap the old plan must still be whole
        seen.append(Path(dst).read_text(encoding="utf-8"))
        real(src, dst)
    monkeypatch.setattr(ai_director.os, "replace", replace)
    plan = _run(tmp_path, monkeypatch, {"chapters": [{"title": "T", "scenes": [
        _scene("clip0", 0, 8)]}]})
    assert seen == ['{"old": true}'] and plan["source"] == "ai"
    assert not list(tmp_path.glob("*.tmp"))


def test_tagger_without_key_does_not_stop_the_run(tmp_path, monkeypatch, capsys):
    """First run with no key: the edit must go on (the director has a fallback plan)."""
    import providers
    from blocks import media_tagger

    def no_key(settings):
        raise RuntimeError("GEMINI_API_KEY missing (add it to .env)")
    monkeypatch.setattr(providers, "get_provider", no_key)
    proxy = tmp_path / "p.mp4"
    proxy.write_bytes(b"x")
    index = {"clips": {"a": {"proxy_path": str(proxy)}}}
    assert media_tagger.run({}, {}, tmp_path, tmp_path, index) is index
    assert "visual_summary" not in index["clips"]["a"]   # still untagged: a later run with a key tags it
    assert "GEMINI_API_KEY missing" in capsys.readouterr().out


def test_an_answer_that_never_comes_is_waited_for_twice_not_five_times(provider):
    class ReadTimeout(Exception):
        pass
    for error, calls in ((ReadTimeout("timed out"), 2), (ConnectionError("reset"), 5)):
        seen = []

        def fn(client):
            seen.append(1)
            raise error
        with pytest.raises(type(error)):
            provider._call_transient(fn, None, "m")
        assert len(seen) == calls
    answers = [ConnectionError("reset"), ReadTimeout("timed out"), "ok"]  # a short error does not use up the second wait

    def mixed(client):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    assert provider._call_transient(mixed, None, "m") == "ok"
