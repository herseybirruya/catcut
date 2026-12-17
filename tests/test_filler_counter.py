"""filler_counter: which words count, where they fall in the video, and that it is off by default."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import filler_counter as fc  # noqa: E402

ON = {"filler_counter": {"enabled": True, "word": "şey"}}


def seg(text, start=0.0, end=10.0):
    return {"start": start, "end": end, "text": text}


@pytest.mark.parametrize("text, n", [
    ("Şey, yani şey, gidelim", 2),
    ("şeyy bilmiyorum", 1),                       # stretched
    ("bir şey, her şey, hiçbir şey, çok şey", 0),  # an ordinary noun: not a filler
    ("şeyler aldık, şeyi gördün mü", 0),          # other forms are nouns too
    ("Ş̧ey değil", 0), ("Şey dedim", 1),  # decomposed letters, as macOS writes them
    ("", 0)])
def test_which_words_count(text, n):
    assert len(fc.hits([seg(text)], "şey")) == n


def test_time_is_guessed_from_the_place_in_the_sentence():
    assert fc.hits([seg("aaaa şey", 10.0, 18.0)], "şey") == [15.0]


def test_bad_segments_are_skipped():
    assert fc.hits([{"text": "şey"}, None and {}, seg("şey", "x"), seg("şey")], "şey") == [0.0]


def _plan():
    return [{"chapter_id": 1, "scenes": [
                {"scene_id": "s1", "clip_id": "a", "start": 2.0, "end": 12.0, "role": "a_roll"},
                {"scene_id": "s2", "clip_id": "a", "start": 0.0, "end": 12.0, "role": "b_roll"}]},
            {"chapter_id": 2, "scenes": [
                {"scene_id": "s3", "clip_id": "b", "start": 0.0, "end": 5.0, "role": "a_roll"},
                {"scene_id": "s4", "clip_id": "b", "start": 0.0, "end": 1.0, "role": "outro"}]}]


INDEX = {"clips": {"a": {"transcript_segments": [seg("şey şey", 0.0, 10.0)]},  # 0.0 and 4.0
                   "b": {"transcript_segments": [seg("so like um", 0.0, 3.0), seg("şey", 4.0, 5.0)]},
                   "c": {}}}


def test_numbers_run_through_the_whole_video_in_playing_order():
    marks, note, n = fc.marks(_plan(), INDEX, ON)
    # s1 shows the clip from 2 s: the first "şey" (0 s) is cut away, the second (5.714 s) stays
    assert marks == {"s1": [(3.714, 1)], "s3": [(4.0, 2)]} and n == 2
    assert note == {"s3": "Bu videoda 2 kez “şey” dedim"}  # the last talking scene


def test_other_word_and_language():
    marks, note, n = fc.marks(_plan(), INDEX, {"filler_counter": {"enabled": True, "word": " UM "},
                                               "general": {"language": "en"}})
    assert n == 1 and note == {"s3": "I said “um” 1 times in this video"}


@pytest.mark.parametrize("settings", [{}, {"filler_counter": {"word": "şey"}},
                                      {"filler_counter": {"enabled": True, "word": ""}},
                                      {"filler_counter": {"enabled": True, "word": "iki kelime"}},
                                      {"filler_counter": "on"}])
def test_off_by_default_and_with_a_bad_word(settings):
    assert fc.marks(_plan(), INDEX, settings) == ({}, {}, 0)


def test_no_word_said_no_summary():
    assert fc.marks(_plan(), {"clips": {}}, ON) == ({}, {}, 0)
