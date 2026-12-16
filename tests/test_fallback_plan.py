"""The plan made without AI (quota used up, no key): the requested length, the recording order and
the whole folder are respected. Synthetic indexes only: no FFmpeg, no network."""
import json
import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import providers  # noqa: E402
from blocks import ai_director  # noqa: E402

WORDS = "bugün burada çok güzel bir yer bulduk sonra yola çıktık adanın kuzeyine doğru gidiyoruz".split()
VLOG = {"id": "v", "speech_dominant": True, "pipeline": ["transcriber"]}
RIDE = {"id": "r", "preferred_tags": ["sunset"], "pipeline": []}


def _index(n, seconds, talks=lambda i: False):
    """n clips of `seconds`; talks(i) = clip i is a conversation (sentences and pauses)."""
    rnd, clips = random.Random(1), {}
    for i in range(n):
        clip = {"path": f"/raw/{i:03d}.mp4", "duration": float(seconds), "flags": [],
                "tags": [["road", "scenic", "food", "sunset"][i % 4]], "visual_summary": "x"}
        if talks(i):
            t, segs = 1.0, []
            while t + 4 < seconds - 1:
                d = rnd.uniform(2, 4)
                segs.append({"start": round(t, 2), "end": round(t + d, 2),
                             "text": " ".join(rnd.choice(WORDS) for _ in range(int(d * 2.5) + 2))})
                t += d + rnd.choice([.3, .4, .5, 1.5, 3])
            clip["transcript_segments"] = segs
        clips[f"clip{i:03d}"] = clip
    return {"clips": clips}


def _plan(tmp_path, monkeypatch, length, mode, index):
    def no_ai(settings):
        raise RuntimeError("quota")
    monkeypatch.setattr(providers, "get_provider", no_ai)
    ai_director.run({"ai_director": {"target_length": length}}, mode, tmp_path, tmp_path, index)
    plan = json.loads((tmp_path / "edit_plan.json").read_text(encoding="utf-8"))
    assert plan["source"] == "fallback"
    return plan, [s for ch in plan["chapters"] for s in ch["scenes"]]


def _thirds(pairs, n):
    """Share of the seconds coming from the beginning, middle and end of the folder."""
    out = [0.0] * 3
    for clip_id, sec in pairs:
        out[int(clip_id[4:]) * 3 // n] += sec
    return [x / sum(out) for x in out]


@pytest.mark.parametrize("length", ["short", "medium", "long", "series"])
@pytest.mark.parametrize("kind", ["vlog", "ride"])
def test_three_hours_become_the_requested_length(tmp_path, monkeypatch, kind, length):
    mode, talks = (VLOG, lambda i: i % 2 == 0) if kind == "vlog" else (RIDE, lambda i: False)
    plan, scenes = _plan(tmp_path, monkeypatch, length, mode, _index(60, 180, talks))
    prof = ai_director.LENGTH_PROFILES[length]
    lo, hi = prof["total"]
    assert lo <= plan["qa"]["total_seconds"] / 60 <= hi
    if prof["episodes"]:
        assert prof["episodes"][0] <= len(plan["chapters"]) <= prof["episodes"][1]
    # recording order: the spoken story in a vlog (B-roll illustrates it), every shot in a montage
    story = [(s["clip_id"], s["start"]) for s in scenes if kind == "ride" or s["role"] == "a_roll"]
    assert story == sorted(story)
    assert min(_thirds([(s["clip_id"], s["end"] - s["start"]) for s in scenes], 60)) > 0.25
    if kind == "vlog":  # cutaways come from around the moment they illustrate
        cutaways = [(o["clip_id"], o["duration"]) for s in scenes for o in s.get("overlays", [])]
        assert min(_thirds(cutaways, 60)) > 0.25


def test_one_long_recording_is_used_from_start_to_end(tmp_path, monkeypatch):
    plan, scenes = _plan(tmp_path, monkeypatch, "short", VLOG, _index(3, 3600, lambda i: i == 0))
    assert 8 <= plan["qa"]["total_seconds"] / 60 <= 12
    spoken = [s for s in scenes if s["role"] == "a_roll"]
    per_third = [sum(s["end"] - s["start"] for s in spoken if s["start"] // 1200 == k) for k in range(3)]
    assert min(per_third) > 0.25 * sum(per_third)


def test_small_folder_keeps_all_its_speech(tmp_path, monkeypatch):
    index = _index(6, 40, lambda i: i % 2 == 0)
    _, scenes = _plan(tmp_path, monkeypatch, "series", VLOG, index)
    for cid in ("clip000", "clip002", "clip004"):
        said = sum(s["end"] - s["start"] for s in scenes if s["clip_id"] == cid and s["role"] == "a_roll")
        total = sum(g["end"] - g["start"] for g in index["clips"][cid]["transcript_segments"])
        assert said > 0.75 * total


def test_every_clip_appears_before_any_clip_repeats(tmp_path, monkeypatch):
    _, scenes = _plan(tmp_path, monkeypatch, "short", RIDE, _index(8, 25))
    assert {s["clip_id"] for s in scenes} == {f"clip{i:03d}" for i in range(8)}


def test_files_added_later_go_to_their_place(tmp_path, monkeypatch):
    index = _index(8, 25)
    index["clips"] = {"late": {**index["clips"].pop("clip003")}, **index["clips"]}
    index["clips"]["late"] = index["clips"].pop("late")  # indexed last, recorded fourth
    _, scenes = _plan(tmp_path, monkeypatch, "short", RIDE, index)
    order = list(dict.fromkeys(s["clip_id"] for s in scenes))
    assert order.index("late") == 3
    assert ai_director._recorded(index).index("late") == 3  # cutaway choice uses the same order


def test_clips_too_short_to_use_give_an_empty_plan_not_a_crash():
    assert ai_director._fallback([{"id": "a", "dur": 0.0, "tags": [], "flags": []}],
                                 ai_director._cfg({}), set(), 60, 2) == {"chapters": []}


def test_a_cut_far_over_the_chosen_length_is_said(capsys):
    scenes = lambda minutes: [{"scenes": [{"start": 0, "end": minutes * 60}]}]
    ai_director._say_if_length_is_off(scenes(80), ai_director.LENGTH_PROFILES["series"])
    assert not capsys.readouterr().out   # 45-70 minutes were asked: near enough
    ai_director._say_if_length_is_off(scenes(80) + scenes(84), ai_director.LENGTH_PROFILES["series"])
    assert capsys.readouterr().out == ("[ai_director] NOTICE: the cut is 164 min, you chose 45-70 min. "
                                       "To shorten it, remove scenes or choose a shorter length\n")


def test_a_cut_far_under_the_chosen_length_is_said_unless_the_footage_is_that_short(capsys):
    scenes, prof = [{"scenes": [{"start": 0, "end": 17 * 60}]}], ai_director.LENGTH_PROFILES["series"]
    ai_director._say_if_length_is_off(scenes, prof, 20, 15)
    assert not capsys.readouterr().out
    ai_director._say_if_length_is_off(scenes, prof, 120, 18)
    assert capsys.readouterr().out == ("[ai_director] NOTICE: the cut is 17 min, you chose 45-70 min. "
                                       "About 18 min of usable speech was found in the footage\n")


def test_hours_of_footage_with_little_talk_is_not_too_much():
    prof = ai_director.LENGTH_PROFILES["series"]
    rules = " ".join(ai_director._pacing_rules("series", 20, prof, 120, 45))
    assert "TOO MUCH" not in rules and "meaningful" in rules
    assert "TOO MUCH" in " ".join(ai_director._pacing_rules("series", 20, prof, 240, 200))


def _talk(*clips):
    """Index and speech of talking clips: 10 s thoughts, 2 s apart, (clip id, minutes) in filming order."""
    speech = {c: [{"start": t, "end": t + 10, "text": "x"} for t in range(0, int(m * 60) - 10, 12)] for c, m in clips}
    return {"clips": {c: {"path": f"/v/{i}.mp4", "duration": m * 60, "tags": []}
                      for i, (c, m) in enumerate(clips)}}, speech


def _scene(cid, a, b, role="a_roll"):
    return {"scene_id": "", "clip_id": cid, "start": a, "end": b, "role": role, "tags": []}


def test_conversations_the_ai_skipped_fill_the_chosen_length_in_filming_order():
    index, speech = _talk(("a", 5), ("b", 10), ("c", 4), ("d", 5))
    chapters = [{"title": "A", "scenes": [_scene("a", 0, 10)]}, {"title": "D", "scenes": [_scene("d", 0, 10)]}]
    added = ai_director._add_skipped_talk(chapters, index, speech, 11 * 60)
    total = sum(ai_director._secs(ch["scenes"], "a_roll") for ch in chapters)
    assert added and 11 * 60 <= total < 11.5 * 60
    assert list(dict.fromkeys(s["clip_id"] for ch in chapters for s in ch["scenes"])) == ["a", "b", "c", "d"]
    spans = [(s["clip_id"], s["start"], s["end"]) for ch in chapters for s in ch["scenes"]]
    assert spans == sorted(spans) and all(p[0] != n[0] or p[2] <= n[1] for p, n in zip(spans, spans[1:]))
    assert ai_director._add_skipped_talk(chapters, index, speech, 5 * 60) == 0.0   # long enough: untouched


def test_a_chapter_grown_far_too_long_is_split_where_another_clip_starts():
    chapters = [{"title": "A", "scenes": [_scene("a", 0, 300)]},
                {"title": "B", "scenes": [_scene("b", 0, 600), _scene("b", 620, 1300), _scene("c", 0, 1200)]}]
    ai_director._split_long_chapters(chapters, 3, 25 * 60)
    assert [(c["chapter_id"], c["title"], len(c["scenes"])) for c in chapters] == [(1, "A", 1), (2, "B", 2), (3, "B (2)", 1)]
    ai_director._split_long_chapters(chapters, 3, 60)   # never more chapters than allowed
    assert len(chapters) == 3


@pytest.mark.parametrize("length", ["long", "series"])
def test_the_ai_is_told_to_choose_when_there_is_far_more_footage_than_asked_for(length):
    prof = ai_director.LENGTH_PROFILES[length]
    rules = lambda minutes: " ".join(ai_director._pacing_rules(length, prof["default"], prof, minutes))
    assert "TOO MUCH" not in rules(prof["total"][1]) and "meaningful" in rules(prof["total"][1])
    crowded = rules(240)   # "keep all speech" and "45-70 minutes" cannot both be followed
    assert f"stay under {prof['total'][1]} minutes" in crowded and "meaningful" not in crowded


def test_a_retry_without_an_answer_keeps_the_ai_edit(tmp_path, monkeypatch):
    def no_ai(settings):
        raise RuntimeError("503 UNAVAILABLE")
    monkeypatch.setattr(providers, "get_provider", no_ai)
    plan, settings = tmp_path / "edit_plan.json", {"ai_director": {"keep_ai_plan": True}}
    plan.write_text('{"source": "ai", "chapters": []}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="the edit you have is kept: .*503"):
        ai_director.run(settings, RIDE, tmp_path, tmp_path, _index(20, 60))
    assert json.loads(plan.read_text(encoding="utf-8")) == {"source": "ai", "chapters": []}
    plan.write_text('{"source": "fallback", "chapters": []}', encoding="utf-8")   # nothing better to keep
    ai_director.run(settings, RIDE, tmp_path, tmp_path, _index(20, 60))
    assert json.loads(plan.read_text(encoding="utf-8"))["chapters"]
