"""The plan of a music video without talking: the right moments, one visit per clip, day before night."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import ai_director, montage_planner as mp  # noqa: E402

MODE = json.loads((ai_director.ROOT / "modes" / "peaceful_ride.json").read_text(encoding="utf-8"))


def _index(**durations):
    return {"clips": {k: {"duration": d, "path": f"/x/{k}.mp4", "tags": ["night"] if k == "dark" else ["road"], "flags": []}
                      for k, d in durations.items()}}


def _moments(duration, shows="wanted", light="day", quality=3):
    return [{"t": t + 3.0, "shows": shows, "light": light, "quality": quality} for t in range(0, int(duration) - 5, 6)]


def test_one_visit_per_clip_and_day_before_night():
    index = _index(dark=200, a=200, b=200)
    notes = {"dark": _moments(200, light="night"), "a": _moments(200), "b": _moments(200, light="sunset")}
    scenes = mp.choose(index, notes, ["dark", "b", "a"], 240)
    visits = [s["clip_id"] for i, s in enumerate(scenes) if not i or scenes[i - 1]["clip_id"] != s["clip_id"]]
    assert visits == ["a", "b", "dark"]
    for cid in visits:
        own = [s for s in scenes if s["clip_id"] == cid]
        assert len(own) == 6 and all(x["end"] < y["start"] for x, y in zip(own, own[1:]))


def test_rooms_and_blurred_moments_are_left_out():
    notes = {"a": _moments(60) + [{"t": 80, "shows": "other", "light": "day", "quality": 3},
                                  {"t": 95, "shows": "wanted", "light": "day", "quality": 2}], "b": _moments(60, "other")}
    scenes = mp.choose(_index(a=100, b=60), notes, ["a", "b"], 240)
    assert {s["clip_id"] for s in scenes} == {"a"} and max(s["end"] for s in scenes) < 75


def test_many_clips_stay_short_and_all_get_a_turn():
    names = [f"c{i:02d}" for i in range(40)]
    index = _index(**{n: 60 for n in names})
    scenes = mp.choose(index, {n: _moments(60) for n in names}, names, 240)
    assert sum(s["end"] - s["start"] for s in scenes) <= 240 and len({s["clip_id"] for s in scenes}) == 40


def test_views_are_mixed_in_but_do_not_take_over():
    notes = {"a": _moments(100, quality=4) + [dict(m, t=m["t"] + 100) for m in _moments(100, "scenery", quality=4)]}
    shown = [s["reason"].split(",")[0] for s in mp.choose(_index(a=200), notes, ["a"], 240)]
    assert shown.count("scenery") == 2 and shown.count("wanted") == 4


def test_moments_are_looked_at_once(tmp_path, monkeypatch):
    pytest.importorskip("google.genai")
    from blocks import media_tagger
    monkeypatch.setattr(media_tagger, "_frames", lambda proxy, dur, *a: [(3.0, b"x"), (9.0, b"x")])
    calls = []

    class Provider:
        def ask_json(self, prompt, schema, models=None, low_res=False):
            calls.append([p for p in prompt if isinstance(p, str)])
            return {"frames": [{"n": n, "shows": "wanted", "light": "day", "quality": 2} for n in (1, 2, 3, 4)]}, "m"
    for _ in range(2):
        notes = mp.look(Provider(), _index(a=12, b=12), ["a", "b"], "riding", tmp_path)
    assert len(calls) == 1 and calls[0][:4] == ["Frame 1:", "Frame 2:", "Frame 3:", "Frame 4:"]
    assert [m["t"] for m in notes["b"]] == [3.0, 9.0]


def test_without_ai_the_mode_still_makes_a_short_video(tmp_path, monkeypatch):
    import providers
    monkeypatch.setattr(providers, "get_provider", lambda s: (_ for _ in ()).throw(RuntimeError("no key")))
    index = _index(dark=300, a=300, b=300)
    ai_director.run({"ai_director": {"target_length": "series"}}, MODE, tmp_path, tmp_path, index)
    plan = json.loads((tmp_path / "edit_plan.json").read_text(encoding="utf-8"))
    scenes = [s for c in plan["chapters"] for s in c["scenes"]]
    assert plan["source"] == "fallback" and scenes[-1]["clip_id"] == "dark"
    assert 60 < sum(s["end"] - s["start"] for s in scenes) <= 260


def test_a_clip_judged_strictly_still_gets_a_short_turn():
    notes = {"a": _moments(60), "b": _moments(60, quality=2), "c": _moments(60, quality=1)}
    shown = [s["clip_id"] for s in mp.choose(_index(a=60, b=60, c=60), notes, ["a", "b", "c"], 240)]
    assert shown.count("b") == 2 and shown.count("a") > 2 and "c" not in shown


def test_more_footage_gives_a_longer_video_up_to_the_limit():
    def secs(clips, dur):
        names = [f"c{i:02d}" for i in range(clips)]
        got = mp.choose(_index(**{n: dur for n in names}), {n: _moments(dur) for n in names}, names, 900)
        return sum(s["end"] - s["start"] for s in got)
    assert secs(4, 120) < secs(4, 400) < secs(12, 400) <= secs(60, 400) <= 900


def test_a_long_video_gets_parts_that_never_split_a_clip():
    scenes = [{"clip_id": f"c{i // 8}", "start": i * 8, "end": i * 8 + 5} for i in range(96)]   # 12 clips, 8 min
    got = mp.parts(scenes)
    assert len(got) == 3 and [s for g in got for s in g] == scenes
    assert all(a[-1]["clip_id"] != b[0]["clip_id"] for a, b in zip(got, got[1:]))
    assert len(mp.parts(scenes[:24])) == 1


def test_a_song_with_a_quiet_start_does_not_stretch_the_first_shot():
    ch = [{"scenes": [{"clip_id": "a", "start": 10, "end": 15, "role": "b_roll"},
                      {"clip_id": "b", "start": 10, "end": 15, "role": "b_roll"}]}]
    ai_director._snap_to_beats(ch, _index(a=100, b=100), [[9.5, 23.4, 24.0]], 0.0)
    assert [s["end"] for s in ch[0]["scenes"]] == [15, 14.5]
