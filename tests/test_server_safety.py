"""ui_server.py guards: nothing the user made is overwritten without a way back, and the
local server only answers local pages."""
import json
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402

real_start_process = ui_server._start_process  # the ws fixture replaces it


@pytest.fixture
def ws(tmp_path, monkeypatch):
    w = tmp_path / "workspace"
    (w / "outputs").mkdir(parents=True)
    for name, path in {"WORKSPACE": w, "OUTPUTS_DIR": w / "outputs",
                       "MEDIA_INDEX": w / "media_index.json", "KEY_SHOTS": w / "key_shots.json",
                       "EDIT_PLAN": w / "edit_plan.json", "EDIT_PLAN_BAK": w / "edit_plan.bak.json",
                       "SETTINGS_FILE": tmp_path / "settings.json"}.items():
        monkeypatch.setattr(ui_server, name, path)
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    started = []
    monkeypatch.setattr(ui_server, "_start_process", lambda cmd, mode, folder=None: started.append(mode))
    monkeypatch.setattr(ui_server, "_test_started", started, raising=False)
    return w


client = TestClient(ui_server.app)


# ---- only local pages may talk to the server (DNS rebinding) --------------------------

def test_get_from_a_foreign_host_is_refused(ws):
    assert client.get("/api/settings", headers={"host": "evil.example:8000"}).status_code == 403
    assert client.get("/api/settings").status_code == 200


def test_post_from_a_foreign_origin_is_refused(ws):
    r = client.post("/api/settings", json={}, headers={"origin": "http://evil.example"})
    assert r.status_code == 403


def test_intro_setting_cannot_be_used_to_read_any_file(ws, tmp_path):
    secret = tmp_path / ".env"
    secret.write_text("GEMINI_API_KEY=x", encoding="utf-8")
    ui_server.SETTINGS_FILE.write_text(json.dumps({"intro": {"file_path": str(secret)}}), encoding="utf-8")
    assert client.get("/api/proxy/intro").status_code == 404


# ---- Generate Draft keeps the hand-edited cut reachable through Undo ------------------

def test_generate_draft_backs_up_the_current_plan(ws, tmp_path, monkeypatch):
    ui_server.EDIT_PLAN.write_text('{"chapters": ["hand-edited"]}', encoding="utf-8")
    ui_server.EDIT_PLAN_BAK.write_text('{"chapters": ["older"]}', encoding="utf-8")
    ui_server._set_state(pending_edits=True)
    raw = tmp_path / "raw"
    raw.mkdir()
    r = client.post("/api/run", json={"mode": "cinematic_vlog", "input_folder": str(raw)})
    assert r.status_code == 200, r.text
    assert json.loads(ui_server.EDIT_PLAN_BAK.read_text(encoding="utf-8")) == {"chapters": ["hand-edited"]}
    assert ui_server._test_started == ["cinematic_vlog"]


def test_render_jobs_wait_for_a_running_reel_or_kit_job(ws, tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    ui_server.EDIT_PLAN.write_text('{"chapters": []}', encoding="utf-8")
    ui_server.MEDIA_INDEX.write_text('{"clips": {}}', encoding="utf-8")
    with ui_server.REELS_LOCK:  # a reel render is reading outputs/final_draft.mp4
        assert client.post("/api/run", json={"mode": "cinematic_vlog", "input_folder": str(raw)}).status_code == 409
        assert client.post("/api/rerender", json={"excluded": [], "final": False}).status_code == 409
    assert ui_server._test_started == []


# ---- starred shots survive a moment when the index cannot be read ---------------------

def test_key_shots_are_not_wiped_when_the_index_is_unreadable(ws):
    ui_server.KEY_SHOTS.write_text('{"key_shots": {"abc": {"placement": "hook"}}}', encoding="utf-8")
    ui_server.MEDIA_INDEX.write_text('{"clips": {"abc": {"pa', encoding="utf-8")  # half-written
    r = client.post("/api/key-shots", json={"key_shots": [{"clip_id": "abc", "placement": "hook"}]})
    assert r.status_code == 409
    assert "abc" in json.loads(ui_server.KEY_SHOTS.read_text(encoding="utf-8"))["key_shots"]


# ---- two requests at once never lose an update ---------------------------------------

def test_concurrent_settings_updates_all_land(ws):
    errors = []

    def save(i):
        try:
            ui_server.update_settings({f"k{i}": i})
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=save, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    saved = json.loads(ui_server.SETTINGS_FILE.read_text(encoding="utf-8"))
    assert saved == {f"k{i}": i for i in range(40)}


# ---- New Project is all-or-nothing ---------------------------------------------------

def test_new_project_rolls_back_when_a_file_is_locked(ws, monkeypatch):
    ui_server.MEDIA_INDEX.write_text('{"clips": {}}', encoding="utf-8")
    ui_server.EDIT_PLAN.write_text('{"chapters": []}', encoding="utf-8")
    (ws / "outputs" / "final_4k.mp4").write_bytes(b"render")
    real = ui_server.os.rename

    def rename(src, dst):
        if Path(src).name == "outputs" and Path(src).parent == ws:
            raise PermissionError("in use by the video player")  # Windows, file still open
        return real(src, dst)

    monkeypatch.setattr(ui_server.os, "rename", rename)
    r = client.post("/api/project/reset", json={})
    assert r.status_code == 409
    assert ui_server.MEDIA_INDEX.is_file() and ui_server.EDIT_PLAN.is_file()
    assert (ws / "outputs" / "final_4k.mp4").read_bytes() == b"render"
    assert not (ws / "archive").exists() or not any((ws / "archive").iterdir())


def test_renderer_warnings_reach_the_ui_notice(ws):
    run = ui_server.RunState()
    run.append("[renderer] WARNING: rendered without: music in chapter 2")
    assert run.info()["notice"] == "WARNING: rendered without: music in chapter 2"
    run.append("[renderer] FAILED: chapter 1; final_draft.mp4 not updated")
    assert run.info()["notice"].startswith("FAILED: chapter 1")


def test_mode_name_cannot_point_outside_the_modes_folder(ws):
    r = client.post("/api/run", json={"mode": "..\\settings", "input_folder": "."})
    assert r.status_code == 400


# ---- reels: kept candidates keep their previews and can be removed by hand ------------

@pytest.fixture
def reels(ws, monkeypatch):
    d = ws / "outputs" / "reels"
    d.mkdir()
    monkeypatch.setattr(ui_server, "REELS_DIR", d)
    monkeypatch.setattr(ui_server, "REELS_FILE", ws / "outputs" / "reels_candidates.json")
    return d


def test_resuggest_keeps_previews_of_kept_candidates(reels):
    for name in ("reel_01_preview.mp4", "reel_02_preview.mp4"):
        (reels / name).write_bytes(b"x")
    assert ui_server._clear_stale_previews(keep={"reel_01"}) == 1
    assert (reels / "reel_01_preview.mp4").is_file() and not (reels / "reel_02_preview.mp4").exists()


def test_any_reel_candidate_can_be_deleted(reels):
    ui_server.REELS_FILE.write_text(json.dumps({"candidates": [{"id": "reel_01", "source": "ai"}]}),
                                    encoding="utf-8")
    (reels / "reel_01.mp4").write_bytes(b"x")
    assert client.delete("/api/reels/reel_01").status_code == 200
    assert json.loads(ui_server.REELS_FILE.read_text(encoding="utf-8"))["candidates"] == []
    assert not (reels / "reel_01.mp4").exists()


def test_draft_for_another_folder_leaves_no_cross_project_undo(ws, tmp_path):
    old, new = tmp_path / "trip_a", tmp_path / "trip_b"
    old.mkdir(), new.mkdir()
    (new / "b.mp4").write_bytes(b"raw")
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": {"c1": {"path": str(old / "a.mp4")}}}),
                                     encoding="utf-8")
    ui_server.EDIT_PLAN.write_text('{"chapters": ["cut of trip a"]}', encoding="utf-8")
    ui_server.EDIT_PLAN_BAK.write_text('{"chapters": ["older"]}', encoding="utf-8")
    r = client.post("/api/run", json={"mode": "cinematic_vlog", "input_folder": str(new)})
    assert r.status_code == 200, r.text
    assert not ui_server.EDIT_PLAN_BAK.exists()  # Undo would render clips the index no longer has
    kept = list((ws / "archive").glob("trip_a_*/edit_plan.json"))  # ...but the cut is not lost
    assert len(kept) == 1 and "cut of trip a" in kept[0].read_text(encoding="utf-8")


def test_draft_for_a_subfolder_leaves_no_cross_project_undo(ws, tmp_path, monkeypatch):
    trip = tmp_path / "trip"
    (trip / "day2").mkdir(parents=True)
    (trip / "day2" / "b.mp4").write_bytes(b"raw")
    monkeypatch.setattr(ui_server.RUN, "input_folder", str(trip))
    ui_server.EDIT_PLAN.write_text('{"chapters": ["whole trip"]}', encoding="utf-8")
    r = client.post("/api/run", json={"mode": "cinematic_vlog", "input_folder": str(trip / "day2")})
    assert r.status_code == 200, r.text
    assert not ui_server.EDIT_PLAN_BAK.exists()  # day1 clips leave the index with this run
    assert len(list((ws / "archive").glob("trip_*/edit_plan.json"))) == 1


def test_project_folder_with_a_dot_in_its_name(ws, tmp_path, monkeypatch):
    monkeypatch.setattr(ui_server.RUN, "input_folder", None)
    raw = tmp_path / "Kapadokya.2026"
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": {
        "a": {"path": str(raw / "a.mp4")}, "b": {"path": str(raw / "b.mp4")}}}), encoding="utf-8")
    assert ui_server._project_folder() == raw
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": {"a": {"path": str(raw / "a.mp4")}}}),
                                     encoding="utf-8")
    assert ui_server._project_folder() == raw


def test_render_jobs_keep_the_selected_folder(ws, monkeypatch):
    """Re-render and Undo pass no folder: the project must not forget where its footage is."""
    monkeypatch.setattr(ui_server, "RUN", ui_server.RunState())
    monkeypatch.setattr(ui_server.subprocess, "Popen", lambda *a, **k: object())
    monkeypatch.setattr(ui_server, "_pump", lambda *a: None)
    real_start_process(["py", "-u", "x"], "cinematic_vlog", "/raw/Trip")
    ui_server.RUN.status = "done"
    real_start_process(["py", "-u", "x"], "rerender")
    assert ui_server.RUN.info()["input_folder"] == "/raw/Trip"


def test_cut_and_split_number_new_scenes_the_same_way(ws):
    def plan():
        return {"chapters": [{"chapter_id": 1, "scenes": [
            {"scene_id": "s1", "clip_id": "c1", "start": 0, "end": 10, "role": "a_roll"},
            {"scene_id": "s1b", "clip_id": "c1", "start": 10, "end": 20, "role": "a_roll"}]}]}
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": {"c1": {"path": "/raw/a.mp4", "duration": 30}}}),
                                     encoding="utf-8")
    ids = []
    for url, body in (("/api/scene-edit", {"cut_range": [4, 6]}), ("/api/scene-split", {"split_sec": 5})):
        ui_server.EDIT_PLAN.write_text(json.dumps(plan()), encoding="utf-8")
        r = client.post(url, json={"chapter_idx": 0, "scene_idx": 0, **body})
        assert r.status_code == 200, r.text
        ids.append([s["scene_id"] for s in r.json()["chapters"][0]["scenes"]])
    assert ids == [["s1", "s1b2", "s1b"]] * 2


def test_the_bar_moves_inside_one_big_file():
    run = ui_server.RunState()
    run.status, run.mode = "running", "cinematic_vlog"
    run.append("[orchestrator] running 'proxy_maker'")
    run.append("[proxy_maker] (1/2) encoding big.mov")
    start = run._percent()
    run.append("[proxy_maker] (1/2) 50% big.mov")
    assert run.info()["step"] == [1, 2, 50] and run._percent() == start + 5
    run.append("[proxy_maker] (2/2) encoding small.mov")
    assert run.info()["step"] == [2, 2] and run._percent() == start + 10
    run.append("[proxy_maker] (2/2) encoding 50% off.mov")  # a file name is not a percentage
    assert run.info()["step"] == [2, 2]


def test_time_left_in_a_step_ignores_what_was_ready_before(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(ui_server.time, "time", lambda: now[0])
    run = ui_server.RunState()
    run.status, run.mode = "running", "cinematic_vlog"

    def say(text, after=0.0):
        now[0] += after
        run.append(text)
    say("[orchestrator] running 'proxy_maker'")
    for i in range(1, 7):
        say(f"[proxy_maker] ({i}/10) cached  {i}.mov")
    say("[proxy_maker] (7/10) encoding 7.mov")
    say("[renderer] (1/30) not this block", 40)
    assert run.info()["step_left"] is None       # nothing measured yet
    say("[proxy_maker] (8/10) encoding 8.mov", 20)
    assert run.info()["step_left"] == 180        # 8, 9 and 10 are left, a minute each
    say("[proxy_maker] (8/10) 50% 8.mov", 30)
    assert run.info()["step_left"] == 150
    now[0] += 30
    assert run.info()["step_left"] == 120        # counts down between two lines
    now[0] += 500
    assert run.info()["step_left"] is None       # the guess was wrong: say nothing
    say("[orchestrator] running 'renderer'")
    say("[renderer] (1/30) scene a", 45)         # measuring light and music first: not the pace
    say("[renderer] (12/30) scene l", 20)        # ten of these came from an unchanged chapter
    assert run.info()["step_left"] == 380


def test_the_bar_moves_scene_by_scene_while_rendering():
    run = ui_server.RunState()
    run.status, run.mode = "running", "cinematic_vlog"
    run.append("[orchestrator] running 'renderer'")
    start = run._percent()
    run.append("[renderer] (6/11) scene c1_s06")
    middle = run._percent()
    run.append("[renderer] (11/11) scene c1_s11")
    assert start < middle < run._percent() < 100
    assert run.info()["step"] == [11, 11]
    run.append("[orchestrator] running 'proxy_maker'")
    assert run.info()["step"] is None


def test_a_render_only_job_uses_the_whole_bar():
    run = ui_server.RunState()
    run.status, run.mode = "running", "rerender"
    run.reset_progress("renderer")
    assert run._percent() <= 5
    run.append("[renderer] (6/11) scene c1_s06")
    assert 40 <= run._percent() <= 60


def test_a_half_watched_video_does_not_hold_its_file(tmp_path):
    folder = tmp_path / "outputs"
    folder.mkdir()
    video = folder / "final_draft.mp4"
    video.write_bytes(b"0123456789")
    stream = ui_server._iter_file(video, 2, 9, chunk=3)
    assert next(stream) == b"234"
    folder.rename(tmp_path / "archived")  # Windows refuses this while a file inside is open
    assert list(stream) == []             # gone: the stream ends, nothing is raised
    (tmp_path / "archived").rename(folder)
    assert b"".join(ui_server._iter_file(video, 2, 9, chunk=3)) == b"23456789"


def test_a_stream_never_mixes_two_versions_of_a_video(tmp_path):
    video = tmp_path / "final_draft.mp4"
    video.write_bytes(b"old old old")
    stream = ui_server._iter_file(video, 0, 10, chunk=4)
    assert next(stream) == b"old "
    video.write_bytes(b"a longer new one")
    assert list(stream) == []


def test_a_failed_job_says_why():
    run = ui_server.RunState()
    run.status = "running"
    run.append("[transcriber] 2 clip(s) to transcribe")
    run.append("Traceback (most recent call last):")
    run.append('  File "x.py", line 3, in run')
    run.append("RuntimeError: [transcriber] No speech-to-text engine found. Install it")
    run.append("[ui] process finished with exit code 1")
    assert run.info()["notice"] is None  # only once the job is over
    run.status = "error"
    assert run.info()["notice"] == "No speech-to-text engine found. Install it"
    run.notice = "chapter 1"  # a block's own summary is better than the traceback
    assert run.info()["notice"] == "chapter 1"


def test_outputs_flags_4k_files(tmp_path, monkeypatch):
    """The preview player is pinned to drafts: the UI skips everything flagged final."""
    monkeypatch.setattr(ui_server, "OUTPUTS_DIR", tmp_path)
    names = ("chapter_01.mp4", "chapter_01_4k.mp4", "final_draft.mp4", "final_4k.mp4")
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    assert {o["name"] for o in ui_server.list_outputs() if o["final"]} == {
        "chapter_01_4k.mp4", "final_4k.mp4"}
    # rendered by an older version, not opened since: plain chapter names hold 4K
    (tmp_path / ".chapter_cache.json").write_text('{"draft_mode": false}', encoding="utf-8")
    assert {o["name"] for o in ui_server.list_outputs() if not o["final"]} == {"final_draft.mp4"}


def test_looks_are_listed_for_the_ui():
    from blocks import renderer
    looks = TestClient(ui_server.app).get("/api/looks").json()
    assert [k["id"] for k in looks] == list(renderer.LOOKS) and looks[0]["id"] == "none"
    assert all(set(k) == {"id", "tr", "en"} and k["tr"] and k["en"] for k in looks)


def test_joining_the_scenes_is_not_shown_as_the_last_scene():
    run = ui_server.RunState()
    run.status, run.mode = "running", "rerender"
    run.reset_progress("renderer")
    run.append("[renderer] (4/5) scene s4")
    run.append("[renderer] joining the scenes")
    assert (run.info()["stage"], run.info()["step"], run.info()["step_left"]) == ("join", None, None)
    run.append("[renderer] (5/5) scene s5")  # the next chapter
    assert (run.info()["stage"], run.info()["step"]) == ("render", [5, 5])


def test_the_page_is_told_when_the_backup_model_made_the_edit(monkeypatch, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text('{"ai": {"gemini_model": "main"}}', encoding="utf-8")
    monkeypatch.setattr(ui_server, "SETTINGS_FILE", settings)
    origin = lambda **plan: ui_server._plan_origin({"source": "ai", **plan}).get("ai_backup")
    assert origin(ai_model="backup") is True and origin(ai_model="main") is False   # plans from before
    assert origin(ai_model="main", ai_model_wanted="other") is True
    assert origin(ai_model="backup", ai_model_wanted="backup") is False and origin() is None
    assert ui_server._untagged({"a": {"proxy_path": "p"}, "b": {"proxy_path": "p", "tags": ["x"]},
                                "c": {"proxy_path": "p", "visual_summary": ""}, "d": {}}) == 1
