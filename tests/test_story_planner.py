"""Story first: the AI only picks numbered sentences, and nothing is added to reach a length."""
import json

import pytest

from blocks import ai_director, story_planner as sp


def _speech(n, text="Burada kahvaltı gerçekten çok ucuz"):
    return [{"start": i * 4.0, "end": i * 4.0 + 3.5, "text": f"{text} {i}"} for i in range(n)]


def _clip(name, dur, segs=()):
    return {"path": f"/v/{name}.mp4", "duration": dur, "tags": [], "flags": [], "visual_summary": name,
            "transcript_segments": list(segs)}


@pytest.fixture
def footage():
    a, b = _speech(40), _speech(20, "Motor kiralamak da kolay oldu")
    index = {"clips": {"talk": _clip("DJI_20260929101559_a", 160, a), "ride": _clip("DJI_20260930101559_b", 80, b),
                       "sea": _clip("DJI_20260929120000_c", 60), "bad": _clip("DJI_20260929130000_d", 60)}}
    index["clips"]["bad"]["flags"] = ["pocket_shot"]
    return index, {"talk": a, "ride": b}


NOTES = {"clips": [
    {"id": "talk", "concept": "sohbet", "sections": [
        {"from": 0, "to": 3, "kind": "behind_camera", "topic": "kamera", "quality": 1},
        {"from": 4, "to": 7, "kind": "greeting", "topic": "selam", "quality": 2},
        {"from": 8, "to": 25, "kind": "talk", "topic": "kahvaltı", "quality": 3},
        {"from": 26, "to": 30, "kind": "farewell", "topic": "veda", "quality": 2},
        {"from": 31, "to": 39, "kind": "behind_camera", "topic": "kurgu", "quality": 1}]},
    {"id": "ride", "concept": "motor", "sections": [{"from": 0, "to": 19, "kind": "talk", "topic": "motor", "quality": 2}]}]}
part = lambda sid, scenic="": {"section": sid, "why": "", "scenic_clip_before": scenic}
STORY = {"episodes": [{"title": "Ada", "premise": "", "ending": "", "parts": [   # the goodbye stands too early
    part("1.2"), part("1.4"), part("1.3"), part("2.1", "sea"), part("2.1"), part("9.9"), part("1.1")]}]}


def _ask(check=None, shots=None, log=None):
    def ask(prompt, schema, step):
        if log is not None:
            log.append((step, prompt))
        return {"notes": NOTES, "story": STORY, "check": check or {"drop": [], "opening_ok": True, "ending_ok": True},
                "shots": {"shots": shots or []}}[step]
    return ask


def test_the_story_opens_with_the_greeting_ends_with_the_goodbye_and_leaves_camera_talk_out(footage, tmp_path):
    raw, _ = sp.plan(*footage, _ask(), tmp_path, skip_flags={"pocket_shot"})
    scenes = raw["chapters"][0]["scenes"]
    assert [(s["clip_id"], s["role"]) for s in scenes] == [
        ("talk", "a_roll"), ("sea", "b_roll"), ("ride", "a_roll"), ("talk", "a_roll")]
    assert (scenes[0]["start"], scenes[0]["end"]) == (16.0, 103.5)   # greeting and topic, uncut
    assert (scenes[-1]["start"], scenes[-1]["end"]) == (104.0, 123.5)


def test_a_talk_is_read_once_and_unusable_pictures_are_never_offered(footage, tmp_path):
    log = []
    sp.plan(*footage, _ask(log=log), tmp_path, skip_flags={"pocket_shot"})
    sp.plan(*footage, _ask(log=log), tmp_path, skip_flags={"pocket_shot"})
    assert [s for s, _ in log].count("notes") == 1
    story = next(p for s, p in log if s == "story")
    assert "\nsea|" in story and "\nbad|" not in story and "kamera" not in story


def test_the_last_check_may_not_take_the_episode_apart(footage, tmp_path):
    raw, rep = sp.plan(*footage, _ask({"drop": [{"from": 1, "to": 40}, {"from": 5, "to": 6}]}), tmp_path)
    assert rep[0]["dropped"] == 2


def test_pictures_stay_rare_and_off_the_first_and_last_lines(footage, tmp_path):
    index, speech = footage
    lines = [{"clip_id": "talk", "i": i, "part": 0} for i in range(40)]
    shots = [{"line": n, "clip": "sea"} for n in (1, 10, 11, 20, 30, 35, 40)] + [{"line": 15, "clip": "nope"}]
    assert sp.choose_shots(lines, index, speech, ["sea"], _ask(shots=shots)) == {10: "sea", 20: "sea", 30: "sea"}


def test_files_are_ordered_by_the_date_in_their_name_not_by_folder():
    clips = {"late": {"path": "/v/DJI_20260927102608_x.mp4"}, "night": {"path": "/v/KP_night.mp4"},
             "first": {"path": "/v/z_party/DJI_20260926165256_y.mp4"}}
    assert sp.filming_order({"clips": clips}) == ["first", "late", "night"]


def test_a_short_story_is_not_filled_up_and_shows_only_the_pictures_it_asked_for(footage, tmp_path, monkeypatch, capsys):
    index, _ = footage

    class Provider:
        def ask_json(self, prompt, schema, models=None):
            step = {id(sp.NOTES_SCHEMA): "notes", id(sp.STORY_SCHEMA): "story",
                    id(sp.CHECK_SCHEMA): "check", id(sp.SHOTS_SCHEMA): "shots"}[id(schema)]
            return _ask(shots=[{"line": 12, "clip": "sea"}])(prompt, schema, step), (models or ["lite"])[0]
    monkeypatch.setattr("providers.get_provider", lambda settings, name=None: Provider())
    ai_director.run({"ai_director": {"target_length": "series"}},
                    {"id": "m", "speech_dominant": True, "pipeline": ["transcriber"]}, None, tmp_path, index)
    plan = json.loads((tmp_path / "edit_plan.json").read_text(encoding="utf-8"))
    scenes = [s for ch in plan["chapters"] for s in ch["scenes"]]
    said = [s for s in scenes if s["role"] == "a_roll"]
    assert plan["source"] == "ai" and plan["ai_model"] == ai_director.STORY_MODEL
    assert said[0]["start"] >= 15 and said[-1]["end"] < 124.5   # no camera talk at either end
    assert [o["clip_id"] for s in scenes for o in s.get("overlays", [])] == ["sea"]
    assert all("shots" not in s for s in scenes)


def test_a_slow_greeting_before_the_first_sentence_is_heard():
    said = [{"start": 10.0, "end": 14.4, "text": "Selamlar."}, {"start": 14.4, "end": 16.4, "text": "Adadayız."},
            {"start": 16.4, "end": 20.0, "text": "Burası adanın en sakin yeri galiba."}]
    clip = _clip("a", 20, [{"start": 1.0, "end": 5.0, "text": "Tamam."}, *said])
    assert ai_director._usable_speech(clip) == said


def test_a_greeting_moves_to_the_front_together_with_its_talk():
    sec = lambda cid, kind="talk": {"clip_id": cid, "kind": kind}
    sections = {"1.1": sec("pai"), "2.1": sec("isle", "greeting"), "2.2": sec("isle"), "2.3": sec("isle", "farewell"),
                "3.1": sec("boat")}
    order = [{"section": s} for s in ("1.1", "2.1", "2.2", "2.3", "3.1")]
    assert [p["section"] for p in sp._tidy(order, sections)] == ["2.1", "2.2", "1.1", "3.1", "2.3"]


def test_silence_stays_while_something_is_shown():
    segs = [{"start": 0, "end": 4, "text": "a"}, {"start": 7, "end": 11, "text": "b"}]
    cfg = {"max_speech_gap_sec": 1.2, "min_scene_duration_sec": 2}
    cut = lambda **k: [{"scenes": [{"clip_id": "c", "start": 0, "end": 11, "role": "a_roll", **k}]}]
    talk, eating = cut(), cut(pauses=True)
    ai_director._tighten_speech(talk, {"c": segs}, cfg), ai_director._tighten_speech(eating, {"c": segs}, cfg)
    assert (len(talk[0]["scenes"]), len(eating[0]["scenes"])) == (2, 1)
