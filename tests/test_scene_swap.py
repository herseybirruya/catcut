"""Swap by tag: other unused footage for a B-roll scene or the cutaway over a talking scene, for
exactly as long as before, without touching what is being said."""
import copy
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402

client = TestClient(ui_server.app)


def _clip(name, dur, tags, segs=(), flags=()):
    return {"path": f"/raw/{name}.mp4", "duration": dur, "tags": list(tags), "flags": list(flags),
            "visual_summary": name, "transcript_segments":
            [{"start": a, "end": b, "text": f"{name} {a} " + "bugün hava çok güzel " * int(b - a)} for a, b in segs]}


CLIPS = {
    "talk": _clip("01_talk", 40, ["talking", "food"], [(0, 5), (5.5, 10), (12, 20), (21, 30)]),
    "boat": _clip("02_boat", 20, ["boat", "sea"]),
    "sea2": _clip("03_sea", 20, ["sea", "scenic", "child_visible"]),
    "road": _clip("04_road", 20, ["road"]),
    "tiny": _clip("05_tiny", 1.5, ["boat", "sea"]),
    "dark": _clip("06_dark", 20, ["boat", "sea"], flags=["pocket_shot"]),
    "full": _clip("07_full", 20, ["boat", "sea"], [(0, 20)]),
    "opener": _clip("intro_file", 20, ["intro", "boat"]),
}


def _scene(sid, cid, a, b, role, **kw):
    return {"scene_id": sid, "clip_id": cid, "start": a, "end": b, "role": role,
            "tags": CLIPS[cid]["tags"], **kw}


PLAN = {"chapters": [{"title": "A", "scenes": [
    _scene("in", "opener", 0, 3, "intro"),
    _scene("b1", "boat", 2.0, 6.0, "b_roll", mute_original_audio=True, key_shot=True, effects=["punch_in"]),
    _scene("t1", "talk", 0.0, 10.0, "a_roll", overlays=[
        {"clip_id": "road", "clip_start": 4.0, "offset_sec": 7.0, "duration": 3.0, "tags": ["road"],
         "topic": "road"}]),
    _scene("t2", "talk", 10.0, 20.0, "a_roll", overlays=[
        {"clip_id": "road", "clip_start": 7.0, "offset_sec": 0.0, "duration": 2.0, "tags": ["road"]}]),
    _scene("t3", "talk", 21.0, 30.0, "a_roll")]}]}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    w = tmp_path / "workspace"
    w.mkdir()
    for name, path in {"WORKSPACE": w, "MEDIA_INDEX": w / "media_index.json",
                       "KEY_SHOTS": w / "key_shots.json", "EDIT_PLAN": w / "edit_plan.json",
                       "EDIT_PLAN_BAK": w / "edit_plan.bak.json",
                       "SETTINGS_FILE": tmp_path / "settings.json"}.items():
        monkeypatch.setattr(ui_server, name, path)
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": CLIPS}), encoding="utf-8")
    ui_server.EDIT_PLAN.write_text(json.dumps(PLAN), encoding="utf-8")
    return w


def _saved():
    return json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))["chapters"][0]["scenes"]


def _swap(**kw):
    return client.post("/api/scene-swap", json={"chapter_idx": 0, "clip_id": "sea2", "start": 1.0, **kw})


def test_options_are_unused_silent_footage_best_tag_match_first(ws):
    d = client.get("/api/scene-swap-options/0/1").json()
    assert d["target"] == "scene" and d["duration"] == 4.0 and d["scene_id"] == "b1"
    ids = [o["clip_id"] for o in d["options"]]
    assert ids[0] == "sea2" and d["options"][0]["shared_tags"] == ["sea"]
    assert not {"tiny", "dark", "full", "opener"} & set(ids)  # short, unusable, all speech, intro file
    for o in d["options"]:
        assert o["end"] - o["start"] == pytest.approx(4.0) and o["end"] <= CLIPS[o["clip_id"]]["duration"]
        assert len(o["reason"]) == 2 and all(o["reason"])
    boat = next(o for o in d["options"] if o["clip_id"] == "boat")  # another moment of the same clip
    assert boat["end"] <= 2.0 or boat["start"] >= 6.0
    road = next(o for o in d["options"] if o["clip_id"] == "road")
    assert road["end"] <= 4.0 or road["start"] >= 9.0


def test_tag_filter_and_counts(ws):
    d = client.get("/api/scene-swap-options/0/1", params={"tag": "road"}).json()
    assert [o["clip_id"] for o in d["options"]] == ["road"]
    counts = {t["tag"]: t["count"] for t in d["tags"]}
    assert counts["sea"] == 2 and counts["road"] == 1 and "child visible" not in counts


def test_every_offered_option_can_be_used(ws):
    for si in (1, 2):
        before = ui_server.EDIT_PLAN.read_bytes()
        for o in client.get(f"/api/scene-swap-options/0/{si}").json()["options"]:
            ui_server.EDIT_PLAN.write_bytes(before)
            r = _swap(scene_idx=si, clip_id=o["clip_id"], start=o["start"])
            assert r.status_code == 200, (o, r.text)


def test_broll_swap_keeps_length_and_is_one_undoable_edit(ws):
    r = _swap(scene_idx=1, scene_id="b1")
    assert r.status_code == 200 and r.json()["swapped"] == "scene" and r.json()["saved"]
    s = _saved()[1]
    assert (s["clip_id"], s["start"], s["end"], s["scene_id"]) == ("sea2", 1.0, 5.0, "b1")
    assert s["mute_original_audio"] is True and s["effects"] == ["punch_in"] and "key_shot" not in s
    assert json.loads(ui_server.EDIT_PLAN_BAK.read_text(encoding="utf-8")) == PLAN
    assert ui_server._pending()


def test_talking_scene_swaps_only_the_cutaway_over_the_whole_cut(ws):
    d = client.get("/api/scene-swap-options/0/2").json()
    assert d["target"] == "overlay" and d["duration"] == 5.0 and d["current"]["clip_id"] == "road"
    assert _swap(scene_idx=2).json()["swapped"] == "overlay"
    t1, t2 = _saved()[2:4]
    old1, old2 = PLAN["chapters"][0]["scenes"][2:4]
    for new, old in ((t1, old1), (t2, old2)):
        assert {k: new[k] for k in ("clip_id", "start", "end")} == {k: old[k] for k in ("clip_id", "start", "end")}
    (a,), (b,) = t1["overlays"], t2["overlays"]
    assert (a["clip_id"], a["clip_start"], a["offset_sec"], a["duration"]) == ("sea2", 1.0, 7.0, 3.0)
    assert (b["clip_id"], b["clip_start"], b["duration"]) == ("sea2", 4.0, 2.0) and "topic" not in a


@pytest.mark.parametrize("body, code", [
    ({"scene_idx": 0}, 400),                                    # intro is locked
    ({"scene_idx": 4}, 400),                                    # talking, nothing shown over it
    ({"scene_idx": 99}, 404), ({"scene_idx": -1}, 404),
    ({"scene_idx": 1, "scene_id": "other"}, 409),
    ({"scene_idx": 1, "clip_id": "tiny", "start": 0}, 400),     # too short
    ({"scene_idx": 1, "clip_id": "road", "start": 6}, 400),     # used by the cutaway
    ({"scene_idx": 1, "clip_id": "nope"}, 400), ({"scene_idx": 1, "clip_id": "opener"}, 400),
    ({"scene_idx": 1, "start": -1}, 400), ({"scene_idx": 1, "start": "nan"}, 400),
    ({"scene_idx": 1, "start": None}, 400), ({}, 400),
    ({"scene_idx": 2, "overlay_idx": 5}, 400)])
def test_refused_swaps_leave_the_plan_alone(ws, body, code):
    r = _swap(**body)
    assert r.status_code == code and r.json()["detail"]
    assert _saved() == PLAN["chapters"][0]["scenes"] and not ui_server.EDIT_PLAN_BAK.exists()


def test_no_swap_while_rendering_or_without_a_plan(ws, monkeypatch):
    ui_server.EDIT_PLAN.unlink()
    assert _swap(scene_idx=1).status_code == 400
    monkeypatch.setattr(ui_server.RUN, "info", lambda: {"status": "running"})
    assert _swap(scene_idx=1).status_code == 409
    assert client.get("/api/scene-swap-options/0/1").status_code == 409


def test_free_footage_between_the_regular_steps_is_found():
    from blocks.ai_director import FILL_GAP_S, _pool_window
    index = {"clips": {"x": {"duration": 12.0, "tags": []}}}
    win = _pool_window(index, {}, {"x": [(0.0, 11.0 - FILL_GAP_S - 2.5)]}, 3.0, set(), set(), {}, "x")
    assert win[:3] == ("x", 8.5, 3.0)  # no regular step starts there
