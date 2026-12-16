"""Going back to an archived project: everything returns, and a failure loses neither project."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402
from blocks import proxy_maker  # noqa: E402

client = TestClient(ui_server.app)


@pytest.fixture
def ws(tmp_path, monkeypatch):
    w = tmp_path / "workspace"
    (w / "outputs").mkdir(parents=True)
    (w / "proxies").mkdir()
    for name, path in {"WORKSPACE": w, "OUTPUTS_DIR": w / "outputs", "KIT_FILE": w / "outputs" / "publish_kit.json",
                       "REELS_FILE": w / "outputs" / "reels_candidates.json", "REELS_DIR": w / "outputs" / "reels",
                       "MEDIA_INDEX": w / "media_index.json", "KEY_SHOTS": w / "key_shots.json",
                       "EDIT_PLAN": w / "edit_plan.json", "EDIT_PLAN_BAK": w / "edit_plan.bak.json",
                       "SETTINGS_FILE": tmp_path / "settings.json"}.items():
        monkeypatch.setattr(ui_server, name, path)
    (tmp_path / "settings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(ui_server, "RUN", ui_server.RunState())
    monkeypatch.setattr(ui_server, "_start_process",
                        lambda cmd, mode, folder=None: setattr(ui_server.RUN, "input_folder", folder))
    return w


def make_project(ws, name, cid):
    """The current project: one clip with source + proxy, a plan, a draft, a captured cover."""
    raw = ws.parent / name
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "a.mp4").write_bytes(b"raw")
    proxy = ws / "proxies" / f"{cid}_360p30.mp4"
    proxy.write_bytes(b"proxy")
    ui_server.MEDIA_INDEX.write_text(json.dumps({"clips": {cid: {
        "path": str(raw / "a.mp4"), "proxy_path": str(proxy), "duration": 30.0, "tags": ["sea"]}}}),
        encoding="utf-8")
    ui_server.EDIT_PLAN.write_text(json.dumps({"chapters": [{"chapter_id": 1, "title": name, "scenes": [
        {"scene_id": "in", "clip_id": "intro", "start": 0, "end": 2, "role": "intro"},
        {"scene_id": "s1", "clip_id": cid, "start": 0, "end": 10, "role": "a_roll"}]}]}), encoding="utf-8")
    th = ui_server.OUTPUTS_DIR / "thumbnails"
    th.mkdir(parents=True, exist_ok=True)
    (th / "thumb_01.jpg").write_bytes(b"cover of " + name.encode())
    (ui_server.OUTPUTS_DIR / "final_draft.mp4").write_bytes(b"draft of " + name.encode())
    ui_server.RUN.input_folder = str(raw)
    return raw


def archive(ws):
    r = client.post("/api/project/reset", json={})
    assert r.status_code == 200, r.text
    return Path(r.json()["archived_to"]).name


def projects():
    r = client.get("/api/projects")
    assert r.status_code == 200, r.text
    return r.json()["projects"]


def open_(pid):
    return client.post("/api/projects/open", json={"id": pid})


def tree(ws):
    return {str(p.relative_to(ws)): p.read_bytes() for p in ws.rglob("*") if p.is_file()}


def title():
    return json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))["chapters"][0]["title"]


def test_list_describes_an_archived_project(ws):
    assert projects() == []
    raw = make_project(ws, "Koh Şubat", "aaa")
    pid = archive(ws)
    (p,) = projects()
    assert p["id"] == pid and p["name"] == "Koh Şubat"
    assert (p["chapters"], p["scenes"], p["duration"]) == (1, 2, 12.0)
    assert p["has_draft"] is True and p["has_final"] is False
    assert p["input_folder"] == str(raw) and p["input_folder_exists"] is True
    assert p["size"] > 0 and p["archived_at"] > 1_600_000_000
    assert client.get(p["cover_url"]).content == "cover of Koh Şubat".encode()


def test_open_swaps_the_two_projects(ws):
    raw = make_project(ws, "trip_a", "aaa")
    a = archive(ws)
    make_project(ws, "trip_b", "bbb")
    r = open_(a)
    assert r.status_code == 200, r.text
    out = r.json()
    assert title() == "trip_a" and out["missing_clips"] == [] and out["input_folder"] == str(raw)
    assert (ui_server.OUTPUTS_DIR / "final_draft.mp4").read_bytes() == b"draft of trip_a"
    assert ui_server.RUN.info()["input_folder"] == str(raw)
    assert [p["id"] for p in projects()] == [out["archived_id"]]  # b is kept, a left the archive
    assert not (ws / "archive" / a).exists()
    r = client.post("/api/scene-edit", json={"chapter_idx": 0, "scene_idx": 1, "clip_end": 8})
    assert r.status_code == 200, r.text


def test_a_failed_open_loses_neither_project(ws, monkeypatch):
    make_project(ws, "trip_a", "aaa")
    a = archive(ws)
    make_project(ws, "trip_b", "bbb")
    before, real = tree(ws), ui_server.os.rename

    def rename(src, dst):
        if Path(src) == ws / "archive" / a / "outputs":
            raise PermissionError("in use")
        return real(src, dst)
    monkeypatch.setattr(ui_server.os, "rename", rename)
    r = open_(a)
    assert r.status_code == 409
    after = tree(ws)
    after.pop("clip_cache.json"), before.pop("clip_cache.json")  # only ever grows
    assert after == before
    assert len(projects()) == 1


def test_plan_only_archive_gets_its_clips_from_the_cache(ws):
    """Archives made before project.json existed, by a folder switch: nothing but the plan."""
    raw = make_project(ws, "trip_a", "aaa")
    plan = json.loads(ui_server.EDIT_PLAN.read_text(encoding="utf-8"))
    plan["chapters"][0]["scenes"][1]["overlays"] = [{"clip_id": "ovl", "clip_start": 0, "offset_sec": 1,
                                                     "duration": 2}]
    old = ws / "archive" / "trip_a_20260101_120000"
    old.mkdir(parents=True)
    (old / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    clips = json.loads(ui_server.MEDIA_INDEX.read_text(encoding="utf-8"))["clips"]
    proxy_maker.stash_clips(ws, {**clips, "ovl": {"path": "/gone/o.mp4", "duration": 5.0}, "zzz": {}})
    (ws / "proxies" / "aaa_360p30.mp4").rename(ws / "proxies" / "aaa_480p30.mp4")  # re-encoded since
    for f in (ui_server.MEDIA_INDEX, ui_server.EDIT_PLAN):
        f.unlink()
    (p,) = projects()
    assert p["name"] == "trip_a" and p["archived_at"] == pytest.approx(1767268800, abs=86400)
    r = open_(old.name)
    assert r.status_code == 200, r.text
    assert r.json()["missing_clips"] == [{"clip_id": "ovl", "name": "o.mp4", "path": "/gone/o.mp4",
                                          "known": True, "source": False, "proxy": False, "scenes": ["s1"]}]
    index = json.loads(ui_server.MEDIA_INDEX.read_text(encoding="utf-8"))["clips"]
    assert set(index) == {"aaa", "ovl"} and index["aaa"]["tags"] == ["sea"]
    assert index["aaa"]["proxy_path"].endswith("aaa_480p30.mp4")
    assert str(raw) in index["aaa"]["path"]


def new_folder(ws, name="trip_b", clip="b.mp4"):
    d = ws.parent / name
    d.mkdir(exist_ok=True)
    (d / clip).write_bytes(b"raw")
    return d


def draft(folder):
    return client.post("/api/run", json={"mode": "cinematic_vlog", "input_folder": str(folder)})


def test_folder_switch_moves_the_whole_project(ws):
    make_project(ws, "trip_a", "aaa")
    (ui_server.OUTPUTS_DIR / "final_4k.mp4").write_bytes(b"hours of rendering")
    r = draft(new_folder(ws))
    assert r.status_code == 200, r.text
    (p,) = projects()
    assert r.json()["archived_id"] == p["id"] and p["has_draft"] and p["has_final"] and p["cover_url"]
    assert list(ui_server.OUTPUTS_DIR.iterdir()) == [] and not ui_server.EDIT_PLAN.exists()
    assert "aaa" in proxy_maker.load_clip_cache(ws)
    # the new draft stopped half-way: the old project must not be archived again under its name
    r = draft(new_folder(ws, "trip_c"))
    assert r.status_code == 200 and r.json()["archived_id"] is None
    assert len(list((ws / "archive").iterdir())) == 1
    assert open_(p["id"]).status_code == 200
    assert (ui_server.OUTPUTS_DIR / "final_4k.mp4").read_bytes() == b"hours of rendering"


def test_same_folder_spelled_differently_is_not_a_switch(ws):
    raw = make_project(ws, "trip_a", "aaa")
    spellings = [str(raw), str(raw) + "/", str(raw.parent / "x" / ".." / "trip_a"),
                 ui_server.os.path.relpath(raw) if raw.drive == Path.cwd().drive else str(raw)]
    if (raw.parent / "TRIP_A").exists():  # case-insensitive disk (Windows, macOS)
        spellings.append(str(raw.parent / "TRIP_A"))
    (raw.parent / "x").mkdir()
    for s in spellings:
        r = draft(s)
        assert r.status_code == 200 and r.json()["archived_id"] is None, s
        # clip ids come from the path text: another spelling would analyse every clip again
        assert ui_server.RUN.input_folder == str(raw)
    assert projects() == [] and ui_server.EDIT_PLAN_BAK.is_file()


def test_switch_that_cannot_start_changes_nothing(ws, monkeypatch):
    make_project(ws, "trip_a", "aaa")
    empty = ws.parent / "empty"
    empty.mkdir()
    before = tree(ws)
    assert draft(empty).status_code == 400  # no clips
    assert draft(ws.parent / "nope").status_code == 400
    assert tree(ws) == before

    def refuse(*a, **k):
        raise ui_server.HTTPException(500, "Could not start process")
    monkeypatch.setattr(ui_server, "_start_process", refuse)
    old_folder = ui_server.RUN.input_folder
    assert draft(new_folder(ws)).status_code == 500
    after = tree(ws)
    after.pop("clip_cache.json")
    assert after == before and projects() == [] and ui_server.RUN.input_folder == old_folder


def test_switch_with_a_locked_file_changes_nothing_and_says_what_to_do(ws, monkeypatch):
    make_project(ws, "trip_a", "aaa")
    before, real = tree(ws), ui_server.os.rename

    def rename(src, dst):
        if Path(src) == ws / "outputs":
            raise PermissionError("in use")
        return real(src, dst)
    monkeypatch.setattr(ui_server.os, "rename", rename)
    r = draft(new_folder(ws))
    assert r.status_code == 409 and "sayfayı yenile" in r.text and "reload" in r.text
    after = tree(ws)
    after.pop("clip_cache.json")
    assert after == before and projects() == []


def test_folder_switch_keeps_what_the_old_cut_needs(ws):
    raw = make_project(ws, "trip_a", "aaa")
    (ws / "audio_plan.json").write_text('{"tracks": ["song"]}', encoding="utf-8")
    r = draft(new_folder(ws))
    assert r.status_code == 200, r.text
    (p,) = projects()
    assert p["name"] == "trip_a" and p["input_folder"] == str(raw)
    (ws / "audio_plan.json").write_text('{"tracks": ["other"]}', encoding="utf-8")
    assert open_(p["id"]).status_code == 200
    assert "song" in (ws / "audio_plan.json").read_text(encoding="utf-8")


def test_rename_survives_open_and_re_archive_but_not_a_new_folder(ws):
    make_project(ws, "trip_a", "aaa")
    a = archive(ws)
    r = client.post("/api/projects/rename", json={"id": a, "name": "  Bizim   tatil "})
    assert r.status_code == 200 and r.json()["name"] == "Bizim tatil"
    assert (ws / "archive" / a).is_dir()
    assert open_(a).status_code == 200
    assert projects() == []
    assert draft(new_folder(ws)).status_code == 200
    assert [p["name"] for p in projects()] == ["Bizim tatil"]
    make_project(ws, "trip_b", "bbb")
    archive(ws)
    assert sorted(p["name"] for p in projects()) == ["Bizim tatil", "trip_b"]


def test_source_folder_is_remembered_after_a_restart(ws):
    """All clips sit in a subfolder: after a restart the index alone would name the wrong folder."""
    raw = make_project(ws, "trip_a/day1", "aaa").parent
    ui_server.RUN.input_folder = str(raw)
    assert open_(archive(ws)).status_code == 200
    ui_server.RUN.input_folder = None  # server restarted
    archive(ws)
    assert projects()[0]["input_folder"] == str(raw)


def test_undo_still_reaches_the_rendered_cut_after_reopening(ws):
    make_project(ws, "trip_a", "aaa")
    edit = {"chapter_idx": 0, "scene_idx": 1}
    assert client.post("/api/scene-edit", json={**edit, "clip_end": 8}).status_code == 200
    assert open_(archive(ws)).status_code == 200
    assert client.post("/api/scene-edit", json={**edit, "clip_end": 6}).status_code == 200
    bak = json.loads(ui_server.EDIT_PLAN_BAK.read_text(encoding="utf-8"))
    assert bak["chapters"][0]["scenes"][1]["end"] == 10


@pytest.mark.parametrize("bad", ["", None, "..", ".", "../archive", "nope", "trip\\..", 5, ["x"]])
def test_bad_ids_are_refused(ws, bad):
    make_project(ws, "trip_a", "aaa")
    archive(ws)
    make_project(ws, "trip_b", "bbb")
    before = tree(ws)
    assert open_(bad).status_code in (400, 404)
    assert client.post("/api/projects/rename", json={"id": bad, "name": "x"}).status_code in (400, 404)
    assert tree(ws) == before


def test_symlinked_project_is_refused(ws):
    outside = ws.parent / "outside"
    outside.mkdir()
    (outside / "edit_plan.json").write_text('{"chapters": []}', encoding="utf-8")
    (ws / "archive").mkdir()
    try:
        (ws / "archive" / "link").symlink_to(outside, target_is_directory=True)
    except OSError:  # Windows without the symlink right: a junction is the same trap
        import _winapi
        _winapi.CreateJunction(str(outside), str(ws / "archive" / "link"))
    assert projects() == [] and open_("link").status_code == 404


def test_blank_name_running_job_and_broken_plan_are_refused(ws, monkeypatch):
    make_project(ws, "trip_a", "aaa")
    a = archive(ws)
    for name in ("", "   ", None, 3, "x" * 200):
        assert client.post("/api/projects/rename", json={"id": a, "name": name}).status_code == 400
    monkeypatch.setattr(ui_server.RUN, "status", "running")
    assert open_(a).status_code == 409
    monkeypatch.setattr(ui_server.RUN, "status", "idle")
    with ui_server.REELS_LOCK:
        assert open_(a).status_code == 409
    (ws / "archive" / a / "edit_plan.json").write_text('{"chapters": [', encoding="utf-8")
    assert len(projects()) == 1
    assert open_(a).status_code == 409
    assert (ws / "archive" / a / "edit_plan.json").is_file()


def test_moving_never_overwrites_where_rename_would(tmp_path, monkeypatch):
    """macOS / Linux: os.rename replaces an existing file without a word."""
    monkeypatch.setattr(ui_server.os, "rename", ui_server.os.replace)
    src, dst = tmp_path / "src", tmp_path / "dst"
    for d, text in ((src, "new"), (dst, "old")):
        d.mkdir()
        (d / "edit_plan.json").write_text(text, encoding="utf-8")
    (src / "a.json").write_text("a", encoding="utf-8")
    with pytest.raises(OSError):
        ui_server._move_items(["a.json", "edit_plan.json"], src, dst)
    assert (dst / "edit_plan.json").read_text(encoding="utf-8") == "old"
    assert sorted(p.name for p in src.iterdir()) == ["a.json", "edit_plan.json"]
