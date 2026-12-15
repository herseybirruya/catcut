"""Where the planner cuts around spoken lines, on lines as Whisper really writes them."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import ai_director as d  # noqa: E402

CFG = {k: v["default"] for k, v in d.SETTINGS_SCHEMA.items()}
LINES = [(0.0, 1.68, "Plajda son akşamımız."),
         (3.28, 6.08, "Gün batımı gerçekten anlatıldığı gibiymiş."),
         (7.04, 11.2, "İzlediğiniz için teşekkürler, bir sonraki videoda görüşürüz."),
         (11.2, 12.48, "Hoşçakalın.")]
SPEECH = {"c": [{"start": a, "end": b, "text": t} for a, b, t in LINES]}
INDEX = {"clips": {"c": {"duration": 13.0}}}


def _plan(start, end):
    return [{"scenes": [{"scene_id": "c1_s01", "clip_id": "c", "start": start, "end": end,
                         "role": "a_roll"}]}]


def test_goodbye_written_as_one_word_closes_the_video():
    chapters = _plan(7.04, 12.48)
    assert d._final_beat(chapters, INDEX, SPEECH, CFG)["kind"] == "farewell"
    assert chapters[0]["scenes"][0]["end"] == 12.48  # not trimmed back to the line before it


def test_a_short_sentence_between_two_others_is_kept():
    def keep(end, line_end=5.7):
        lines = [(0, 4, "İlk cümle burada."), (4, line_end, "Bu çok güzel."), (line_end, 10, "Sonraki cümle.")]
        speech = {"c": [{"start": a, "end": b, "text": t} for a, b, t in lines]}
        return d.validate_edit_plan({"chapters": [{"chapter_id": 1, "title": "t", **_plan(4.0, end)[0]}]}, INDEX, CFG,
                                    speech, True)["chapters"]
    for end in (5.7, 5.0):  # the fragment grows to its whole sentence
        scene, = keep(end)[0]["scenes"]
        assert (scene["start"], scene["end"]) == (4.0, 5.7)
    assert not keep(5.1, line_end=5.1)  # too short to follow: still dropped


def test_padding_never_runs_into_a_neighbouring_sentence():
    chapters = _plan(7.04, 11.2)
    d._pad_speech(chapters, INDEX, CFG, SPEECH)
    s = chapters[0]["scenes"][0]
    assert s["end"] == 11.2 and 6.08 <= s["start"] < 7.04
    chapters = _plan(11.2, 12.48)
    d._pad_speech(chapters, INDEX, CFG, SPEECH)
    s = chapters[0]["scenes"][0]
    assert s["start"] == 11.2 and s["end"] == 13.0  # fade-out room up to the clip's end


def test_fallback_plan_keeps_a_short_opening_line():
    summary = [{"id": "c", "dur": 13.0, "tags": [], "flags": [], "speech": [list(x) for x in LINES]}]
    scenes = d._fallback(summary, CFG, set(), 60)["chapters"][0]["scenes"]
    assert scenes[0]["start"] == 0.0


def _usable(segs, duration=13.0):
    clip = {"duration": duration,
            "transcript_segments": [{"start": a, "end": b, "text": t} for a, b, t in segs]}
    return [s["text"] for s in d._usable_speech(clip)]


def test_a_slowly_said_word_belongs_to_the_sentence_it_touches():
    assert _usable(LINES)[-1] == "Hoşçakalın."  # 1 word in 1.28 s
    assert _usable(LINES[:2] + [(11.2, 12.48, "Evet.")])[-1] != "Evet."  # alone: noise, as before
    assert _usable([(0, 3, "Evet."), (3, 6, "Hadi.")]) == []


def test_whispers_subtitle_credit_over_music_is_not_speech():
    from blocks import transcriber
    for text in ("Altyazı M.K.", " altyazı m.k", "Altyazı M.K"):
        assert transcriber.CREDIT_RE.match(text) and _usable([(0, 2, text)], 4.0) == []
    assert not transcriber.CREDIT_RE.match("Altyazı ekledim, M.K. istedi.")


@pytest.mark.parametrize("said, kind", [
    ("Videoyu beğenmeyi unutmayın", "like"), ("Kanala abone olun!", "like"), ("like atmayı unutma", "like"),
    ("Don't forget to subscribe", "like"), ("Bu yemeği çok beğendik", None), ("Beğenmedim ben bunu", None)])
def test_asking_for_a_like_suggests_the_paw(said, kind):
    assert d._moment_kind(said) == kind
