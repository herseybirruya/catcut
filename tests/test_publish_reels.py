"""Publish kit + reels: regenerating never silently destroys finished work, files are written
atomically and timelines match the render. No Gemini needed, FFmpeg only for one test: the module's
own probe / encode / AI helpers are stubbed."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import publish_kit, reels_maker  # noqa: E402

SETTINGS = {"general": {"language": "tr"}, "renderer": {"fps": 30}}


def _scene(sid, clip, start, end, role="a_roll", **kw):
    return {"scene_id": sid, "clip_id": clip, "role": role, "start": start, "end": end,
            "tags": [], **kw}


def _plan(*scenes):
    return {"chapters": [{"chapter_id": 1, "title": "Giriş", "scenes": list(scenes)}]}


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "workspace"
    (w / "outputs" / "reels").mkdir(parents=True)
    (w / "outputs" / "thumbnails").mkdir(parents=True)
    return w


def _no_ai(*a, **k):
    raise RuntimeError("GEMINI_API_KEY missing")


def _guard_writes(monkeypatch, name):
    """Record every write_text target; a direct write onto `name` is torn halfway."""
    seen, real = [], pathlib.Path.write_text

    def write_text(self, data, *a, **k):
        seen.append(self.name)
        if self.name == name:
            real(self, data[:10], *a, **k)
            raise OSError("disk full")
        return real(self, data, *a, **k)
    monkeypatch.setattr(pathlib.Path, "write_text", write_text)
    return seen


# ---------------------------------------------------------------- yayin-reels-1 -----------
def test_video_meme_advances_the_timeline_like_the_renderer(tmp_path, monkeypatch):
    clip, img, sfx = tmp_path / "boom.mp4", tmp_path / "cat.png", tmp_path / "boom.mp3"
    for f in (clip, img, sfx):
        f.write_bytes(b"x")
    monkeypatch.setattr(publish_kit, "ffprobe_duration", lambda p: 5.0)  # capped at 3.0 s
    plan = _plan(_scene("s1", "a", 0, 10, meme_after={"file": str(clip)}),
                 _scene("s2", "a", 10, 20, meme_after=str(img)),
                 _scene("s3", "a", 20, 30, meme_insert=str(sfx)),
                 _scene("s4", "a", 30, 40))
    tl = publish_kit.build_timeline(plan, SETTINGS)
    t0 = {sc["scene_id"]: sc["t0"] for sc in tl}
    assert t0["s2"] == pytest.approx(13.0)  # 10 s scene + 3 s video meme cutaway
    assert t0["s3"] == pytest.approx(23.0)  # image meme is an overlay: no extra time
    assert t0["s4"] == pytest.approx(33.0)  # sound-effect meme is mixed in: no extra time
    meme = next(sc for sc in tl if sc["role"] == "meme")
    assert meme["scene_id"] != "s1" and meme["chapter_id"] == 1
    assert not reels_maker._is_standalone_broll(meme)  # reels keep memes, no B-roll warning


# ---------------------------------------------------------------- yayin-reels-2/-7/-8 ------
def _fake_context(ws):
    seg = {"t0": 1.0, "t1": 20.0, "text": "Bu fiyat inanılmaz pahalı arkadaşlar.",
           "scene_id": "s1", "chapter_id": 1, "clip_id": "a"}
    tl = [{"scene_id": "s1", "chapter_id": 1, "chapter_title": "", "clip_id": "a",
           "role": "a_roll", "src_start": 0, "src_end": 300, "t0": 0.0, "t1": 300.0,
           "tags": [], "key_shot": None, "muted": False, "overlays": []}]
    return lambda *a: (tl, [seg], ws / "outputs" / "final_draft.mp4", 0.0, 300.0)


def _fake_windows(*a, **k):
    return [{"title": f"Kesit {n}", "hook": "Bu fiyat", "reason": "", "score": 80 - n,
             "start_sec": 100.0 * n, "end_sec": 100.0 * n + 30, "source": "fallback",
             "segs": [{"t0": 100.0 * n, "t1": 100.0 * n + 30, "text": "Bu fiyat inanılmaz.",
                       "scene_id": "s1"}]} for n in range(3)]


def test_resuggest_keeps_finished_and_edited_reels(ws, monkeypatch):
    monkeypatch.setattr(reels_maker, "_context", _fake_context(ws))
    monkeypatch.setattr(reels_maker, "_deterministic", _fake_windows)
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    old_at = "2026-01-01T10:00:00+00:00"
    cues = [{"start": 0.0, "end": 1.0, "text": "Phuket'te elle düzeltildi"}]
    old = {"generated_at": old_at, "candidates": [
        {"id": "reel_01", "source": "ai", "start_sec": 1, "end_sec": 30, "cues_edited": True,
         "subtitle_cues": cues, "hook_banner": "Elle yazılmış başlık"},
        {"id": "reel_02", "source": "ai", "start_sec": 40, "end_sec": 70, "cues_edited": False},
        {"id": "reel_03", "source": "ai", "start_sec": 80, "end_sec": 110, "cues_edited": False},
        {"id": "reel_custom_01", "source": "manual", "start_sec": 5, "end_sec": 20,
         "created_at": old_at}]}
    out = ws / "outputs"
    (out / "reels_candidates.json").write_text(json.dumps(old), encoding="utf-8")
    (out / "reels" / "reel_02.mp4").write_bytes(b"finished reel, not yet posted")
    (out / "reels" / "reel_04.mp4").write_bytes(b"older finished reel")

    seen = _guard_writes(monkeypatch, "reels_candidates.json")
    res = reels_maker.suggest_reels(ws, SETTINGS)

    assert "reels_candidates.json" not in seen  # written via tmp + replace
    data = json.loads((out / "reels_candidates.json").read_text(encoding="utf-8"))
    by_id = {c["id"]: c for c in data["candidates"]}
    assert by_id["reel_01"]["subtitle_cues"] == cues  # hand edits survive
    assert by_id["reel_01"]["hook_banner"] == "Elle yazılmış başlık"
    assert by_id["reel_02"]["created_at"] == old_at  # final video stays visible in the UI
    assert "reel_custom_01" in by_id
    new = [c for c in res["candidates"] if c["source"] == "fallback"]
    assert not {"reel_01", "reel_02", "reel_04"} & {c["id"] for c in new}
    # the 0-30s window is the kept reel_01 again: it is not offered a second time
    assert [c["start_sec"] for c in new] == [100.0, 200.0]
    assert (out / "reels" / "reel_02.mp4").read_bytes() == b"finished reel, not yet posted"


@pytest.mark.parametrize("footage, starts", [([["a", 0.0, 0.0]], [100.0, 200.0]), ([["x", 7.0, 0.0]], [0.0, 100.0, 200.0])])
def test_a_kept_reel_of_an_earlier_edit_does_not_block_its_window(ws, monkeypatch, footage, starts):
    monkeypatch.setattr(reels_maker, "_context", _fake_context(ws))
    monkeypatch.setattr(reels_maker, "_deterministic", _fake_windows)
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    (ws / "outputs" / "reels_candidates.json").write_text(json.dumps({"candidates": [
        {"id": "reel_01", "source": "ai", "framing": "crop", "start_sec": 0, "end_sec": 30, "footage": footage}]}), encoding="utf-8")
    res = reels_maker.suggest_reels(ws, SETTINGS)
    assert sorted(c["start_sec"] for c in res["candidates"] if c["source"] == "fallback") == starts
    assert any(c["id"] == "reel_01" for c in res["candidates"])


def test_unreadable_candidates_file_is_backed_up_not_replaced_silently(ws, monkeypatch):
    monkeypatch.setattr(reels_maker, "_context", _fake_context(ws))
    monkeypatch.setattr(reels_maker, "_deterministic", _fake_windows)
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    dst = ws / "outputs" / "reels_candidates.json"
    dst.write_bytes(b'{"candidates": [{"id": "reel_custom_01", "sour')  # torn write
    res = reels_maker.suggest_reels(ws, SETTINGS)
    assert dst.with_suffix(".bak").read_bytes() == b'{"candidates": [{"id": "reel_custom_01", "sour'
    assert any(".bak" in n for n in res["notes"])


# ---------------------------------------------------------------- yayin-reels-3 -----------
def _render_setup(ws, monkeypatch, rc):
    (ws / "outputs" / "final_4k.mp4").write_bytes(b"4k")
    dst = ws / "outputs" / "reels" / "reel_01.mp4"
    dst.write_bytes(b"good reel")
    monkeypatch.setattr(reels_maker.shutil, "which", lambda n: "/bin/" + n)
    monkeypatch.setattr(reels_maker, "ffprobe_duration", lambda p: 60.0)
    monkeypatch.setattr(reels_maker, "_h264_encoder", lambda: "libx264")
    monkeypatch.setattr(reels_maker, "_probe", lambda p: {})

    def run(cmd, **k):
        Path(cmd[-1]).write_bytes(b"half written")
        return SimpleNamespace(returncode=rc, stderr="Conversion failed!")
    monkeypatch.setattr(reels_maker.subprocess, "run", run)
    return dst


def test_failed_reel_render_keeps_the_previous_video(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=1)
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={})
    assert not res["ok"]
    assert dst.read_bytes() == b"good reel"
    assert [f.name for f in dst.parent.iterdir()] == ["reel_01.mp4"]  # no part file left


def test_successful_reel_render_replaces_the_video(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=0)
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={})
    assert res["ok"] and res["path"] == str(dst)
    assert dst.read_bytes() == b"half written"
    assert [f.name for f in dst.parent.iterdir()] == ["reel_01.mp4"]


# ---------------------------------------------------------------- yayin-reels-4 -----------
TL = [{"scene_id": f"s{n}", "chapter_id": 1, "clip_id": "a", "role": "b_roll",
       "t0": 30.0 * n, "t1": 30.0 * n + 30, "overlays": [], "key_shot": None}
      for n in range(5)]


def _thumb_setup(ws, monkeypatch, export_ok):
    th = ws / "outputs" / "thumbnails"
    (th / "thumb_01.jpg").write_bytes(b"old frame")
    (th / "designed_thumb_01.jpg").write_bytes(b"paid AI design")
    monkeypatch.setattr(publish_kit, "_best_in_window",
                        lambda v, times: (times[0], 100.0, 120.0, 50.0, 0.0))

    def export(video, t, dst, size=None):
        if export_ok:
            Path(dst).write_bytes(b"new frame")
        return export_ok
    monkeypatch.setattr(publish_kit, "_export_frame", export)
    return th


def test_failed_thumbnail_export_keeps_old_frames_and_designs(ws, monkeypatch):
    th = _thumb_setup(ws, monkeypatch, export_ok=False)
    assert publish_kit.pick_thumbnails(ws / "v.mp4", TL, th, set(), 4) == []
    assert (th / "thumb_01.jpg").read_bytes() == b"old frame"
    assert (th / "designed_thumb_01.jpg").read_bytes() == b"paid AI design"


def test_new_thumbnails_archive_old_designs_instead_of_deleting(ws, monkeypatch):
    th = _thumb_setup(ws, monkeypatch, export_ok=True)
    done = publish_kit.pick_thumbnails(ws / "v.mp4", TL, th, set(), 4)
    assert len(done) == 4 and (th / "thumb_01.jpg").read_bytes() == b"new frame"
    assert not (th / "designed_thumb_01.jpg").exists()
    archived = list((th / "archive").rglob("designed_thumb_01.jpg"))
    assert len(archived) == 1 and archived[0].read_bytes() == b"paid AI design"
    assert sorted(f.name for f in th.glob("*.jpg")) == [f"thumb_0{n}.jpg" for n in range(1, 5)]


# ---------------------------------------------------------------- yayin-reels-4/-5 (kit) --
def _kit_setup(ws, monkeypatch):
    (ws / "edit_plan.json").write_text(json.dumps(_plan(_scene("s1", "a", 0, 60))),
                                       encoding="utf-8")
    (ws / "outputs" / "final_draft.mp4").write_bytes(b"draft")
    monkeypatch.setattr(publish_kit, "gemini_json", _no_ai)
    monkeypatch.setattr(publish_kit, "ffprobe_duration", lambda p: 60.0)
    monkeypatch.setattr(publish_kit.shutil, "which", lambda n: "/bin/" + n)


@pytest.mark.parametrize("under_speech, want", [("off", ["Song B"]), ("duck", ['"Song A" by X (Jamendo) - https://l', "Song B"])])
def test_songs_heard_in_the_video_are_named_in_the_description(ws, monkeypatch, under_speech, want):
    _kit_setup(ws, monkeypatch)
    talk = _plan(_scene("s1", "a", 0, 30))["chapters"][0]
    views = {"chapter_id": 2, "title": "", "scenes": [{**_scene("s2", "a", 0, 30), "role": "b_roll", "mute_original_audio": True}]}
    (ws / "edit_plan.json").write_text(json.dumps({"chapters": [talk, views]}), encoding="utf-8")
    (ws / "audio_plan.json").write_text(json.dumps({"tracks": [
        {"track": str(ws / "gone.mp3")}, {"track": str(ws / "a.mp3"), "attribution": {"credit": 'Music: "Song A" by X (Jamendo) - https://l'}},
        {"track": str(ws / "Song B.mp3")}, {"track": str(ws / "never used.mp3")}]}), encoding="utf-8")
    for name in ("a", "Song B", "never used"):  # a deleted song is skipped by the renderer too
        (ws / f"{name}.mp3").write_bytes(b"x")
    monkeypatch.setattr(publish_kit, "pick_thumbnails", lambda *a, **k: [])
    kit = publish_kit.generate_publish_kit(ws, {**SETTINGS, "audio": {"music_during_speech": under_speech}})
    assert kit["description"].split("\n\n")[-1].splitlines()[1:] == want


def test_kit_keeps_old_thumbnails_when_no_new_frame_is_made(ws, monkeypatch):
    _kit_setup(ws, monkeypatch)
    th = ws / "outputs" / "thumbnails"
    (th / "thumb_01.jpg").write_bytes(b"old frame")
    (th / "designed_thumb_01.jpg").write_bytes(b"paid AI design")
    old = {"thumbnails": [{"path": str(th / "thumb_01.jpg"), "kind": "b_roll"}],
           "designed_thumbnails": [{"path": str(th / "designed_thumb_01.jpg"),
                                    "name": "designed_thumb_01.jpg",
                                    "source_frame": "thumb_01.jpg"}]}
    (ws / "outputs" / "publish_kit.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(publish_kit, "pick_thumbnails", lambda *a, **k: [])
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert [Path(t["path"]).name for t in kit["thumbnails"]] == ["thumb_01.jpg"]
    assert [d["name"] for d in kit["designed_thumbnails"]] == ["designed_thumb_01.jpg"]


@pytest.mark.parametrize("old_dir", ["/Users/x/old/outputs/thumbnails/", "D:\\old\\outputs\\thumbnails\\", ""])
def test_captures_survive_a_moved_project_folder(ws, monkeypatch, old_dir):
    """The kit stores absolute paths; the files are always in outputs/thumbnails/."""
    _kit_setup(ws, monkeypatch)
    th = ws / "outputs" / "thumbnails"
    (th / "capture_0001000.jpg").write_bytes(b"captured")
    (th / "designed_capture_0001000.jpg").write_bytes(b"paid AI design")
    old = {"thumbnails": [{"path": old_dir + "capture_0001000.jpg", "kind": "custom"},
                          {"path": old_dir + "capture_gone.jpg", "kind": "custom"}, {"kind": "custom"}],
           "designed_thumbnails": [{"path": old_dir + "designed_capture_0001000.jpg",
                                    "source_frame": "capture_0001000.jpg"}]}
    (ws / "outputs" / "publish_kit.json").write_text(json.dumps(old), encoding="utf-8")
    monkeypatch.setattr(publish_kit, "pick_thumbnails", lambda *a, **k: [])
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert [t["path"] for t in kit["thumbnails"]] == [str(th / "capture_0001000.jpg")]
    assert [d["path"] for d in kit["designed_thumbnails"]] == [str(th / "designed_capture_0001000.jpg")]


def test_kit_write_is_atomic_and_keeps_a_capture_made_meanwhile(ws, monkeypatch):
    _kit_setup(ws, monkeypatch)
    th = ws / "outputs" / "thumbnails"
    cap = th / "capture_0001000.jpg"

    def pick(*a, **k):  # the user grabs a frame while the kit is being built
        cap.write_bytes(b"captured")
        publish_kit._update_kit(ws, lambda kit: kit["thumbnails"].append(
            {"path": str(cap), "kind": "custom"}))
        return []
    monkeypatch.setattr(publish_kit, "pick_thumbnails", pick)
    seen = _guard_writes(monkeypatch, "publish_kit.json")
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert "publish_kit.json" not in seen
    assert [Path(t["path"]).name for t in kit["thumbnails"]] == [cap.name]
    saved = json.loads((ws / "outputs" / "publish_kit.json").read_text(encoding="utf-8"))
    assert saved["status"] == "fallback"


# ---------------------------------------------------------------- yayin-reels-9 -----------
def test_half_written_final_4k_falls_back_to_the_draft(ws, monkeypatch):
    out = ws / "outputs"
    (out / "final_4k.mp4").write_bytes(b"no moov atom")
    (out / "final_draft.mp4").write_bytes(b"draft")
    probe = lambda p: None if Path(p).name == "final_4k.mp4" else 60.0
    monkeypatch.setattr(publish_kit, "ffprobe_duration", probe)
    monkeypatch.setattr(reels_maker, "ffprobe_duration", probe)
    tl = [{"t1": 60.0}]
    src, notes = publish_kit.kit_video(ws, tl)
    assert src.name == "final_draft.mp4" and notes
    src, notes = reels_maker.reel_source(ws, "final")
    assert src.name == "final_draft.mp4" and notes


# ---------------------------------------------------------------- yayin-reels-10 ----------
def test_failed_ai_redesign_keeps_the_previous_design(ws, monkeypatch):
    from PIL import Image
    th = ws / "outputs" / "thumbnails"
    Image.new("RGB", (32, 18)).save(th / "thumb_02.jpg")
    (th / "designed_thumb_02.jpg").write_bytes(b"paid AI design")

    def fail(*a, **k):
        raise RuntimeError("gemini-3.1-flash-image: quota exhausted (429)")

    def local(src, dst, *a, **k):
        Image.new("RGB", (32, 18)).save(dst)
        return 32, 18, "font"
    monkeypatch.setattr(publish_kit, "_ai_design", fail)
    monkeypatch.setattr(publish_kit, "style_thumbnail_local", local)
    res = publish_kit.design_thumbnail(ws, "thumb_02.jpg", "Vay be", "ai_design", SETTINGS)
    assert res["ok"] and res["mode_used"] == "local_styled" and res["fallback_note"]
    assert (th / "designed_thumb_02.jpg").read_bytes() == b"paid AI design"
    assert res["name"] != "designed_thumb_02.jpg" and (th / res["name"]).is_file()


# ---------------------------------------------------------------- yayin-reels-11 ----------
def test_capture_uses_the_draft_when_final_4k_is_stale(ws, monkeypatch):
    (ws / "edit_plan.json").write_text(json.dumps(_plan(_scene("s1", "a", 0, 60))),
                                       encoding="utf-8")
    out = ws / "outputs"
    (out / "final_4k.mp4").write_bytes(b"last week's edit")
    (out / "final_draft.mp4").write_bytes(b"current edit")
    monkeypatch.setattr(publish_kit, "ffprobe_duration",
                        lambda p: 90.0 if Path(p).name == "final_4k.mp4" else 60.0)
    monkeypatch.setattr(publish_kit.shutil, "which", lambda n: "/bin/" + n)
    monkeypatch.setattr(publish_kit, "_probe_gray", lambda *a: None)
    used = []
    monkeypatch.setattr(publish_kit, "_export_frame",
                        lambda v, t, dst, size=None: used.append(Path(v).name)
                        or Path(dst).write_bytes(b"f") or True)
    res = publish_kit.capture_thumbnail_frame(ws, 12.5, SETTINGS)
    assert res["ok"] and used == ["final_draft.mp4"] and res["source"] == "final_draft.mp4"


# ---------------------------------------------------------------- yayin-reels-15 ----------
def test_missing_ffprobe_is_reported_not_mistaken_for_a_missing_draft(ws, monkeypatch):
    def run(cmd, **k):
        raise FileNotFoundError(cmd[0])
    monkeypatch.setattr(publish_kit.subprocess, "run", run)
    assert publish_kit.ffprobe_duration(ws / "x.mp4") is None
    (ws / "edit_plan.json").write_text(json.dumps(_plan(_scene("s1", "a", 0, 60))),
                                       encoding="utf-8")
    (ws / "outputs" / "final_draft.mp4").write_bytes(b"draft")
    monkeypatch.setattr(publish_kit, "gemini_json", _no_ai)
    monkeypatch.setattr(publish_kit.shutil, "which", lambda n: None)
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert any("ffprobe" in n for n in kit["notes"])


def test_failed_reel_render_keeps_the_previous_sidecars(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=1)
    monkeypatch.setattr(reels_maker, "subtitle_ffmpeg", lambda: None)
    dst.with_suffix(".ass").write_bytes(b"old subtitles")
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={},
                                  banner_text="Yeni başlık")
    assert not res["ok"]
    assert dst.with_suffix(".ass").read_bytes() == b"old subtitles"
    assert sorted(f.name for f in dst.parent.iterdir()) == ["reel_01.ass", "reel_01.mp4"]


def test_successful_reel_render_replaces_the_sidecars(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=0)
    monkeypatch.setattr(reels_maker, "subtitle_ffmpeg", lambda: None)
    dst.with_suffix(".ass").write_bytes(b"old subtitles")
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={},
                                  banner_text="Yeni başlık")
    assert res["ok"] and dst.with_suffix(".ass").read_bytes() != b"old subtitles"
    assert sorted(f.name for f in dst.parent.iterdir()) == ["reel_01.ass", "reel_01.mp4"]


def test_burned_subtitles_come_from_the_temporary_file(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=0)
    monkeypatch.setattr(reels_maker, "subtitle_ffmpeg", lambda: "ffmpeg-full")
    seen = []
    real_run = reels_maker.subprocess.run

    def run(cmd, **k):
        graph = cmd[cmd.index("-filter_complex") + 1]
        seen.append(("ass=reel_01.part.ass" in graph, (dst.parent / "reel_01.part.ass").is_file()))
        return real_run(cmd, **k)
    monkeypatch.setattr(reels_maker.subprocess, "run", run)
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={},
                                  banner_text="Yeni başlık")
    assert res["ok"] and seen == [(True, True)]
    assert sorted(f.name for f in dst.parent.iterdir()) == ["reel_01.ass", "reel_01.mp4"]


def test_kept_reels_do_not_use_up_the_new_suggestions(ws, monkeypatch):
    monkeypatch.setattr(reels_maker, "_context", _fake_context(ws))
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    monkeypatch.setattr(reels_maker, "_deterministic", lambda *a, **k: [
        {**w, "start_sec": 100.0 * n, "end_sec": 100.0 * n + 30, "score": 80 - n}
        for n, w in enumerate(_fake_windows() * 2)])
    old = {"candidates": [{"id": f"reel_custom_0{n}", "source": "manual", "start_sec": 100.0 * n,
                           "end_sec": 100.0 * n + 30} for n in range(3)]}
    (ws / "outputs" / "reels_candidates.json").write_text(json.dumps(old), encoding="utf-8")
    res = reels_maker.suggest_reels(ws, SETTINGS)
    new = [c["start_sec"] for c in res["candidates"] if c["source"] == "fallback"]
    assert new == [300.0, 400.0, 500.0]  # the free windows, not an empty list


def test_sidecar_that_cannot_be_updated_is_reported_and_cleaned_up(ws, monkeypatch):
    dst = _render_setup(ws, monkeypatch, rc=0)
    monkeypatch.setattr(reels_maker, "subtitle_ffmpeg", lambda: None)
    real = Path.replace

    def replace(self, target):
        if self.name.endswith(".part.ass"):
            raise PermissionError("open in an editor")
        return real(self, target)
    monkeypatch.setattr(Path, "replace", replace)
    res = reels_maker.render_reel(ws, 0, 30, "reel_01", burn_subtitles=False, settings={},
                                  banner_text="Yeni başlık")
    assert res["ok"] and res["subtitles"]["ass_path"] is None
    assert any("reel_01.ass" in w for w in res["warnings"])
    assert [f.name for f in dst.parent.iterdir()] == ["reel_01.mp4"]


def test_top_up_note_counts_what_was_really_added(ws, monkeypatch):
    monkeypatch.setattr(reels_maker, "_context", _fake_context(ws))
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    monkeypatch.setattr(reels_maker, "_deterministic", _fake_windows)
    old = {"candidates": [{"id": f"reel_custom_0{n}", "source": "manual", "start_sec": 100.0 * n,
                           "end_sec": 100.0 * n + 30} for n in range(3)]}
    (ws / "outputs" / "reels_candidates.json").write_text(json.dumps(old), encoding="utf-8")
    res = reels_maker.suggest_reels(ws, SETTINGS)
    assert not [c for c in res["candidates"] if c["source"] == "fallback"]
    assert not any("topped up" in n for n in res["notes"])
    assert any("no new candidate" in n for n in res["notes"])


def test_placeholder_chapter_titles_use_the_video_language():
    from blocks import publish_kit
    tl = [{"chapter_id": 1, "chapter_title": "Chapter 1", "t0": 0.0, "t1": 60.0},
          {"chapter_id": 2, "chapter_title": "Chapter 22 bar", "t0": 60.0, "t1": 120.0},
          {"chapter_id": 3, "chapter_title": "", "t0": 120.0, "t1": 180.0}]
    titles = [c["title"] for c in publish_kit.youtube_chapters(tl, 180.0, "tr")]
    assert titles == ["Bölüm 1", "Chapter 22 bar", "Bölüm 3"]


def test_on_screen_titles_become_youtube_chapters(tmp_path):
    from blocks import publish_kit
    def scene(n, end, text=None, style="title"):
        return {"scene_id": f"s{n}", "clip_id": "c", "role": "a_roll", "start": 0, "end": end,
                **({"caption": {"text": text, "style": style}} if text else {})}
    plan = {"chapters": [{"chapter_id": 1, "title": "Chapter 1", "scenes": [
        scene(1, 4), scene(2, 26, "Phuket'e varış"), scene(3, 20, "250 baht", "price"),
        scene(4, 30, "Gece pazarı"), scene(5, 5, "Su lazım"), scene(6, 40)]}]}
    marks = publish_kit.youtube_chapters(publish_kit.build_timeline(plan, {}), 125.0, "tr")
    # the 4 s before the first title belong to it; a price tag is no chapter
    assert [(m["timestamp"], m["title"]) for m in marks] == [
        ("00:00", "Phuket'e varış"), ("00:50", "Gece pazarı"), ("01:20", "Su lazım")]


# ---------------------------------------------------------------- captions of the video -----
def _spoken(ws, text, start, end, *scenes):
    (ws / "edit_plan.json").write_text(json.dumps(_plan(*scenes)), encoding="utf-8")
    (ws / "media_index.json").write_text(json.dumps({"clips": {"a": {"transcript_segments": [
        {"start": start, "end": end, "text": text}]}}}), encoding="utf-8")


def test_a_sentence_cut_by_two_scenes_is_not_written_twice(ws):
    _spoken(ws, "bir iki üç dört beş altı yedi sekiz", 0, 8,
            _scene("s1", "a", 0, 4), _scene("s2", "a", 4, 8))
    plan, index, _ = publish_kit.load_inputs(ws)
    speech = publish_kit.timeline_speech(publish_kit.build_timeline(plan, SETTINGS), ws, index)
    assert " ".join(s["text"] for s in speech) == "bir iki üç dört beş altı yedi sekiz"
    assert all(s["text"] for s in speech) and len(speech) == 2


def test_captions_are_readable_lines_on_the_video_timeline(ws):
    text = ("Günaydın, bugün adanın en eski kahvaltıcısındayız. Burası sabahın altısında açılıyor ve "
            "balıkçılar denize çıkmadan önce burada oturup uzun uzun sohbet ediyorlar. Harika!")
    _spoken(ws, text, 10, 22, _scene("s0", "b", 0, 5, role="b_roll"), _scene("s1", "a", 10, 22))
    srt = reels_maker.video_captions(ws, SETTINGS)
    blocks = [b.split("\n") for b in srt.strip().split("\n\n")]
    assert [b[0] for b in blocks] == [str(n) for n in range(1, len(blocks) + 1)]
    assert blocks[0][1].startswith("00:00:05,000 --> ")
    assert all(len(line) <= 42 for b in blocks for line in b[2:]) and all(len(b) <= 4 for b in blocks)
    assert " ".join(" ".join(b[2:]) for b in blocks) == text
    times = [t for b in blocks for t in b[1].split(" --> ")]
    assert times == sorted(times) and times[-1] <= "00:00:17,000"


def test_captions_of_a_silent_video_are_empty(ws):
    _spoken(ws, "x", 0, 1, _scene("s0", "b", 0, 5, role="b_roll"))
    assert reels_maker.video_captions(ws, SETTINGS) == ""


def test_captions_endpoint_names_the_file_and_tells_when_the_edit_is_newer(ws, monkeypatch):
    import ui_server
    from fastapi.testclient import TestClient
    client = TestClient(ui_server.app)
    monkeypatch.setattr(ui_server, "WORKSPACE", ws)
    monkeypatch.setattr(ui_server, "_project_folder", lambda: Path("/x/Tayland Günü"))
    monkeypatch.setattr(ui_server, "_read_or", lambda p, d: SETTINGS)
    monkeypatch.setattr(publish_kit, "ffprobe_duration", lambda p: 8.0)
    assert client.get("/api/captions").status_code == 400
    _spoken(ws, "Merhaba dünya.", 0, 8, _scene("s1", "a", 0, 8))
    (ws / "outputs" / "final_draft.mp4").write_bytes(b"x")
    r = client.get("/api/captions").json()
    assert r["filename"] == "tayland_gunu_tr.srt" and "Merhaba dünya." in r["text"] and not r["stale"]
    monkeypatch.setattr(publish_kit, "ffprobe_duration", lambda p: 20.0)
    assert client.get("/api/captions").json()["stale"]
    monkeypatch.setattr(publish_kit, "ffprobe_duration", lambda p: 8.0)  # a 4K video of an earlier edit
    (ws / "outputs" / "final_4k.mp4").write_bytes(b"x")
    assert not client.get("/api/captions").json()["stale"]
    os.utime(ws / "outputs" / "final_4k.mp4", (1, 1))
    assert client.get("/api/captions").json()["stale"]


def test_a_cut_without_speech_gets_no_made_up_title():
    c = {"id": "reel_custom_01", "title": "", "hook": "", "vibe_tags": []}
    assert reels_maker.fallback_hook_banner({**c, "title": "1:00:05–1:00:20"}) == ""
    assert reels_maker.fallback_hook_banner(c) == ""  # it is burned into the video: never "Reel Custom 01"


def test_full_screen_reel_says_when_on_screen_text_is_cut_off(ws, monkeypatch):
    _render_setup(ws, monkeypatch, rc=0)
    scene = {"scene_id": "s1", "clip_id": "a", "role": "a_roll", "start": 0.0, "end": 20.0}
    titled = {**scene, "scene_id": "s2", "caption": {"text": "Varış günü", "style": "title"}}
    (ws / "edit_plan.json").write_text(json.dumps(
        {"chapters": [{"chapter_id": 1, "scenes": [scene, titled]}]}), encoding="utf-8")
    (ws / "media_index.json").write_text('{"clips": {}}', encoding="utf-8")

    def notes(a, b, framing):
        res = reels_maker.render_reel(ws, a, b, "reel_01", framing=framing, burn_subtitles=False,
                                      settings={})
        return [n for n in res["warnings"] if n.startswith("on-screen text")]
    assert notes(0, 30, "crop") == [
        'on-screen text may be cut off at the sides of a full-screen reel: "Varış günü"']
    assert notes(0, 30, "blur_fill") == [] and notes(0, 19, "crop") == []


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_reel_picture_is_as_long_as_its_sound(ws):
    """Scenes with different colour tags make FFmpeg rebuild its filters, which restarts an
    input-side -t for the picture only: the reel ran on, without sound, to the end of the video."""
    out, parts = ws / "outputs", []
    for n, tags in enumerate(([], ["-colorspace", "bt709", "-color_primaries", "bt709"])):
        parts.append(out / f"part{n}.mov")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=30:d=30",
                        "-f", "lavfi", "-i", "sine=d=30", "-pix_fmt", "yuv420p", *tags, str(parts[n])],
                       check=True)
    (out / "parts.txt").write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-i", "parts.txt", "-c", "copy",
                    "final_draft.mp4"], cwd=out, check=True)
    res = reels_maker.render_reel(ws, 17.77, 53.27, "reel_01", burn_subtitles=False, settings={},
                                  quality="preview")
    assert res["ok"], res
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=duration", "-of",
                            "csv=p=0", res["path"]], capture_output=True, encoding="utf-8").stdout
    assert [round(float(x.strip(",")), 1) for x in probe.split()] == [35.5, 35.5]


def test_a_long_hook_banner_ends_at_a_comma_not_in_the_middle_of_a_phrase():
    cut = reels_maker._hook_banner
    assert cut("Bu tabak sadece 250 baht, inanılmaz değil mi?") == "Bu tabak sadece 250 baht"
    assert cut("Neyse, hesabı isteyelim ve sonra hemen otele dönelim") == "Neyse, hesabı isteyelim ve sonra hemen"
    assert cut("Çok acı, su lazım!") == "Çok acı, su lazım"


def test_the_dot_of_an_ordinal_number_does_not_end_a_sentence():
    split = lambda t: reels_maker.SENTENCE_GAP.split(t)
    assert split("Bugün Phuket'te 3. günümüz. Çok sıcak!") == ["Bugün Phuket'te 3. günümüz.", "Çok sıcak!"]
    assert split("Otel 250. Yemek 90.") == ["Otel 250.", "Yemek 90."]
    chunks = reels_maker._chunk_words("Bugün Phuket'te 3. günümüz çok güzel.".split())
    assert not any(c[-1] == "3." for c in chunks) and sum(chunks, []) == "Bugün Phuket'te 3. günümüz çok güzel.".split()


@pytest.mark.parametrize("title, want", [
    ("Tayland gezisi 3. gün gece pazarı turu", "Tayland gezisi 3. gün gece pazarı"),
    ("Dr. Ali ve St. George kilisesi gezisi burada", "Dr. Ali ve St. George kilisesi"),
    ("Burada hiç su yok. Çok sıcak oldu bugün burada", "Burada hiç su yok"),
    ("Pazar çok kalabalıktı. Sonra eve döndük hemen", "Pazar çok kalabalıktı")])
def test_a_shortened_banner_does_not_end_at_an_ordinal_or_abbreviation(title, want):
    assert reels_maker._hook_banner(title) == want


def test_a_video_without_speech_gets_reels_from_its_scenery(ws, monkeypatch):
    _kit_setup(ws, monkeypatch)
    monkeypatch.setattr(reels_maker, "ffprobe_duration", lambda p: 80.0)
    monkeypatch.setattr(reels_maker, "gemini_json", _no_ai)
    scenes = [{**_scene(f"s{i}", "a", i * 8, i * 8 + 8), "role": "b_roll", "mute_original_audio": True,
               "tags": ["sea", "boat"] if i < 4 else ["road"], "key_shot": i == 9} for i in range(10)]
    (ws / "edit_plan.json").write_text(json.dumps(_plan(*scenes)), encoding="utf-8")
    got = reels_maker.suggest_reels(ws, SETTINGS)
    reels = got["candidates"]
    assert len(reels) >= 2 and all(20 <= c["duration_sec"] <= 50 for c in reels)
    assert all(c["start_sec"] % 8 == 0 and c["end_sec"] % 8 == 0 for c in reels)  # whole scenes, on the beat
    assert reels[0]["end_sec"] == 80  # the starred shot first
    assert any("#boat" in c["vibe_tags"] for c in reels)
    assert not any(c.get("broll_inside") for c in reels)
    assert got["notes"] == ["no speech in this video: the Reels come from the scenery"]
    window = reels_maker.clean_reel_window(ws, 8, 40, SETTINGS)
    assert (window["start_sec"], window["end_sec"], window["broll_inside"]) == (8, 40, [])


def test_music_credits_choose_what_the_renderer_plays(ws):
    (ws / "old.mp3").write_bytes(b"x")
    (ws / "audio_plan.json").write_text(json.dumps({"track": str(ws / "old.mp3")}), encoding="utf-8")  # old format
    scene = {"chapter_id": 1, "t0": 10.1, "t1": 10.1 + 3.0, "muted": True, "role": "b_roll"}  # 3 s, a hair less in floats
    assert publish_kit.music_credits(ws, [scene], {}) == ["old"]
    assert publish_kit.music_credits(ws, [scene], {"audio": {"broll_music_volume": 0}}) == []  # music is off
    assert publish_kit.music_credits(ws, [{**scene, "role": "a_roll"}], {}) == []  # speech is never muted


def test_turkish_capital_i_in_tags_and_hooks(ws, monkeypatch):
    assert publish_kit._clean_tags(["#İstanbul_gezisi", "deniz, kum", "Island"], [], 5) == ["istanbul gezisi", "deniz kum", "island"]
    seg = {"text": "Yani ilk gün böyle geçti.", "t0": 0.0, "t1": 4.0}
    assert reels_maker._strip_lead({**seg, "lang": "tr"})[1]["text"] == "İlk gün böyle geçti."
    _kit_setup(ws, monkeypatch)
    assert all(s["lang"] == "tr" for s in reels_maker._context(ws, SETTINGS)[1])


def test_meme_files_with_turkish_names_keep_their_name_and_mood():
    import unicodedata
    from pathlib import Path
    from blocks import meme_library as m
    for form in ("NFC", "NFD"):  # a Mac hands file names over decomposed
        name = lambda s: Path(unicodedata.normalize(form, s))
        assert m._filename_label(name("Şok_Yüz İfadesi.mp4")) == "şok yüz ifadesi"
        assert m._filename_tags(name("Şok_Yüz.mp4"), 5)[0] == "shock"
        assert m._filename_tags(name("ağlayan-kedi.gif"), 5)[0] == "sad"
        assert m._filename_tags(name("ALKIŞ.mp3"), 5)[0] == "applause"
        assert m._filename_tags(name("gülme krizi.mp4"), 5)[0] == "laugh"
    assert m._filename_tags(Path("awkward_blink.mp4"), 5) == ["awkward", "reaction", "funny"]
    assert m._filename_tags(Path("büyük hata.mp4"), 5)[0] == "fail" and m._filename_tags(Path("drumroll.mp3"), 5)[0] == "suspense"
    for name, mood in (("kazandık", "win"), ("komik hatalar", "laugh"), ("hatalar", "fail"), ("sinirliyim", "angry")):
        assert m._filename_tags(Path(name + ".mp4"), 5)[0] == mood, name
    for name in ("hatay_gezisi", "hayırlı_olsun", "sınırlı sayıda", "kazandibi", "bodrum", "ortada", "noktada"):
        assert m._filename_tags(Path(name + ".mp4"), 5) == ["reaction", "funny", "cutaway"], name


def test_names_read_by_an_older_version_are_read_again(tmp_path):
    from blocks import meme_library as m
    folder = m.ensure_meme_folder(tmp_path)
    (folder / "şok.mp3").write_bytes(b"x")
    settings = {"meme_library": {"ai_tagging": False}}
    m.index_memes(tmp_path, tmp_path / "workspace", settings)
    path = tmp_path / "workspace" / m.INDEX_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["memes"].values():
        entry.update(label="ok", tags=["sfx"])
    path.write_text(json.dumps(data), encoding="utf-8")
    m.index_memes(tmp_path, tmp_path / "workspace", settings)
    entry, = json.loads(path.read_text(encoding="utf-8"))["memes"].values()
    assert entry["label"] == "şok" and entry["tags"][0] == "shock"


# ---------------------------------------------------------------- translated captions -------
def _fake_translator(monkeypatch, skip=()):
    asked = []

    def gemini(settings, prompt, schema, temperature=0.6):
        lines = json.loads(prompt[prompt.index("["):])
        asked.append([x["text"] for x in lines])
        return {"lines": [{"n": x["n"], "text": "EN " + x["text"]} for x in lines if x["text"] not in skip]
                + [{"n": 999, "text": "nobody asked"}]}, "m"
    monkeypatch.setattr(publish_kit, "gemini_json", gemini)
    return asked


def test_translated_captions_keep_the_times_and_ask_only_for_new_sentences(ws, monkeypatch):
    asked = _fake_translator(monkeypatch)
    _spoken(ws, "Merhaba dünya. Burası çok güzel.", 0, 8, _scene("s1", "a", 0, 8))
    srt, missing = publish_kit.translated_captions(ws, SETTINGS, "en")
    assert missing == 0 and asked == [["Merhaba dünya.", "Burası çok güzel."]]
    original, blocks = (x.strip().split("\n\n") for x in (reels_maker.video_captions(ws, SETTINGS), srt))
    assert [b.split("\n", 2)[2] for b in blocks] == ["EN Merhaba dünya.", "EN Burası çok güzel."]
    ends = lambda b: (b[0].split("\n")[1][:12], b[-1].split("\n")[1][-12:])
    assert ends(blocks) == ends(original)
    publish_kit.translated_captions(ws, SETTINGS, "en")
    assert len(asked) == 1   # nothing new: no second request
    _spoken(ws, "Merhaba dünya. Burası pahalı.", 0, 8, _scene("s1", "a", 0, 8))
    publish_kit.translated_captions(ws, SETTINGS, "en")
    assert asked[1:] == [["Burası pahalı."]]


def test_a_sentence_the_ai_left_out_stays_in_the_original_language(ws, monkeypatch):
    asked = _fake_translator(monkeypatch, skip=("Burası çok güzel.",))
    _spoken(ws, "Merhaba dünya. Burası çok güzel.", 0, 8, _scene("s1", "a", 0, 8))
    srt, missing = publish_kit.translated_captions(ws, SETTINGS, "en")
    assert missing == 1 and "\nBurası çok güzel.\n" in srt and asked[1:] == [["Burası çok güzel."]]


def test_sentences_done_before_the_quota_ran_out_are_kept(ws, monkeypatch):
    asked = _fake_translator(monkeypatch)
    monkeypatch.setattr(publish_kit, "TRANSLATE_BATCH", 1)
    ok = publish_kit.gemini_json

    def quota(*a, **k):
        if asked:
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return ok(*a, **k)
    monkeypatch.setattr(publish_kit, "gemini_json", quota)
    _spoken(ws, "Merhaba dünya. Burası çok güzel.", 0, 8, _scene("s1", "a", 0, 8))
    with pytest.raises(RuntimeError):
        publish_kit.translated_captions(ws, SETTINGS, "en")
    monkeypatch.setattr(publish_kit, "gemini_json", ok)
    publish_kit.translated_captions(ws, SETTINGS, "en")
    assert asked == [["Merhaba dünya."], ["Burası çok güzel."]]


def test_translated_captions_endpoint(ws, monkeypatch):
    import ui_server
    from fastapi.testclient import TestClient
    client = TestClient(ui_server.app)
    monkeypatch.setattr(ui_server, "WORKSPACE", ws)
    monkeypatch.setattr(ui_server, "_project_folder", lambda: Path("/x/Tayland Günü"))
    monkeypatch.setattr(ui_server, "_read_or", lambda p, d: SETTINGS)
    _fake_translator(monkeypatch)
    _spoken(ws, "Merhaba dünya.", 0, 8, _scene("s1", "a", 0, 8))
    r = client.post("/api/captions/translate").json()
    assert r["filename"] == "tayland_gunu_en.srt" and "EN Merhaba dünya." in r["text"] and r["missing"] == 0

    def no_key(*a, **k):
        raise RuntimeError("GEMINI_API_KEY missing")
    monkeypatch.setattr(publish_kit, "gemini_json", no_key)
    (ws / "outputs" / "captions_en.json").unlink()
    r = client.post("/api/captions/translate")
    assert r.status_code == 400 and "Ayarlar" in r.json()["detail"]


def test_the_ai_does_not_reword_a_title_the_user_put_on_the_video(ws, monkeypatch):
    own = {**_scene("s2", "a", 12, 30), "caption": {"text": "gece pazarı!!", "style": "title"}}
    _spoken(ws, "Merhaba dünya.", 0, 8, _scene("s1", "a", 0, 12), own)
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    plan["chapters"][0]["title"] = "sabah yolu"
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(publish_kit, "gemini_json", lambda *a, **k: (
        {"titles": [], "thumbnail_texts": [], "chapter_titles": ["Sabah Yolu", "Gece Pazarı"], "description": "", "tags": []}, "m"))
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert [c["title"] for c in kit["chapters"]] == ["Sabah Yolu", "gece pazarı!!"]


def test_privacy_warnings_are_times_in_the_kit_and_never_youtube_tags(ws, monkeypatch):
    _kit_setup(ws, monkeypatch)
    market = {**_scene("s1", "a", 0, 30), "tags": ["market", "child_visible"]}
    talk = {**_scene("s2", "a", 30, 60), "tags": ["talking"], "overlays": [
        {"clip_id": "b", "start": 0, "offset_sec": 5, "duration": 4, "tags": ["street", "plate_visible"]}]}
    (ws / "edit_plan.json").write_text(json.dumps(_plan(market, talk)), encoding="utf-8")
    kit = publish_kit.generate_publish_kit(ws, SETTINGS)
    assert [n for n in kit["notes"] if n.startswith("privacy")] == [
        "privacy: a child's face or a readable plate may be visible at 00:00, 00:35; blur it before publishing"]
    assert "market" in kit["tags"] and not [x for x in kit["tags"] if "visible" in x]


def test_a_new_design_moves_the_paid_one_to_the_archive(ws):
    Image = pytest.importorskip("PIL.Image")
    th = ws / "outputs" / "thumbnails"
    Image.new("RGB", (320, 180), "red").save(th / "thumb_01.jpg")
    (th / "designed_thumb_01.jpg").write_bytes(b"paid AI design")
    (ws / "outputs" / "publish_kit.json").write_text(json.dumps({"designed_thumbnails": [
        {"name": "designed_thumb_01.jpg", "mode_used": "ai_design"}]}), encoding="utf-8")
    for _ in range(2):  # the free design made next needs no copy
        assert publish_kit.design_thumbnail(ws, "thumb_01.jpg", "x", "raw", SETTINGS)["ok"]
    assert [p.read_bytes() for p in (th / "archive").rglob("*.jpg")] == [b"paid AI design"]


def test_a_paid_design_is_safe_when_the_new_one_cannot_be_written(ws, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    th = ws / "outputs" / "thumbnails"
    Image.new("RGB", (320, 180), "red").save(th / "thumb_01.jpg")
    paid = th / "designed_thumb_01.jpg"
    paid.write_bytes(b"paid AI design")
    (ws / "outputs" / "publish_kit.json").write_text(json.dumps({"designed_thumbnails": [
        {"name": paid.name, "mode_used": "ai_design"}]}), encoding="utf-8")

    def disk_full(src, dst, *a):
        dst.write_bytes(b"")
        raise OSError("No space left on device")
    monkeypatch.setattr(publish_kit, "style_thumbnail_local", disk_full)
    assert not publish_kit.design_thumbnail(ws, "thumb_01.jpg", "x", "local_styled", SETTINGS)["ok"]
    assert paid.read_bytes() == b"paid AI design" and not list((th / "archive").rglob("*.jpg"))

    def half(a, b):
        b.write_bytes(b"pa")
        raise OSError("No space left on device")
    monkeypatch.setattr(publish_kit.shutil, "copyfile", half)
    assert not publish_kit.design_thumbnail(ws, "thumb_01.jpg", "x", "local_styled", SETTINGS)["ok"]
    assert paid.read_bytes() == b"paid AI design"  # a half copy never goes back over it


def test_a_paid_design_survives_a_new_one_that_breaks_while_it_is_written(ws, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    th = ws / "outputs" / "thumbnails"
    Image.new("RGB", (320, 180), "red").save(th / "thumb_01.jpg")
    paid = th / "designed_thumb_01.jpg"
    paid.write_bytes(b"paid AI design")
    (ws / "outputs" / "publish_kit.json").write_text(json.dumps({"designed_thumbnails": [
        {"name": paid.name, "mode_used": "ai_design"}]}), encoding="utf-8")

    def disk_full(settings, cfg, src, dst, *a):
        dst.write_bytes(b"")
        raise OSError("No space left on device")
    monkeypatch.setattr(publish_kit, "_ai_design", disk_full)
    r = publish_kit.design_thumbnail(ws, "thumb_01.jpg", "x", "ai_design", SETTINGS)
    assert r["ok"] and paid.read_bytes() == b"paid AI design"
    assert not list((th / "archive").rglob("*.jpg"))


def test_a_rewritten_description_is_kept_but_never_written_over_a_newer_kit(ws, monkeypatch):
    import ui_server
    from fastapi.testclient import TestClient
    client = TestClient(ui_server.app)
    kit = ws / "outputs" / "publish_kit.json"
    monkeypatch.setattr(ui_server, "WORKSPACE", ws)
    monkeypatch.setattr(ui_server, "KIT_FILE", kit)
    assert client.post("/api/publish-kit/description", json={"text": "x"}).status_code == 409
    kit.write_text(json.dumps({"generated_at": "t1", "description": "AI", "titles": [1]}), encoding="utf-8")
    assert client.post("/api/publish-kit/description", json={"text": "benim", "generated_at": "t0"}).status_code == 409
    assert client.post("/api/publish-kit/description", json={"text": "benim", "generated_at": "t1"}).json() == {"ok": True}
    assert json.loads(kit.read_text(encoding="utf-8")) == {
        "generated_at": "t1", "description": "benim", "description_edited": True, "titles": [1]}


@pytest.mark.parametrize("bad", [None, [], {"lines": None}, {"lines": [None, "x"]},
                                 {"lines": [{"n": 0, "text": "A"}, {"n": 1, "text": "B"}]},  # counted from 0
                                 {"lines": [{"n": True, "text": "A"}]}])
def test_an_unusable_translation_is_never_kept(ws, monkeypatch, bad):
    _spoken(ws, "Merhaba dünya.", 0, 8, _scene("s1", "a", 0, 8))
    monkeypatch.setattr(publish_kit, "gemini_json", lambda *a, **k: (bad, "m"))
    srt, missing = publish_kit.translated_captions(ws, SETTINGS)
    assert missing == 1 and "Merhaba dünya." in srt
    assert json.loads((ws / "outputs" / "captions_en.json").read_text(encoding="utf-8")) == {}


def test_translated_lines_are_given_when_the_second_round_fails(ws, monkeypatch):
    (ws / "edit_plan.json").write_text(json.dumps(_plan(_scene("s1", "a", 0, 8))), encoding="utf-8")
    (ws / "media_index.json").write_text(json.dumps({"clips": {"a": {"transcript_segments": [
        {"start": 0, "end": 4, "text": "Merhaba dünya."}, {"start": 4, "end": 8, "text": "Burası çok güzel."}]}}}), encoding="utf-8")
    calls = []

    def answer(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return {"lines": [{"n": 1, "text": "Hello world."}]}, "m"
    monkeypatch.setattr(publish_kit, "gemini_json", answer)
    srt, missing = publish_kit.translated_captions(ws, SETTINGS)
    assert missing == 1 and "Hello world." in srt and "Burası çok güzel." in srt


@pytest.mark.parametrize("conf, starts", [({}, 4.0), ({"enabled": True}, 4.0), ({"enabled": False}, 0.0)])
def test_the_intro_counts_in_the_chapter_times_whenever_it_is_in_the_video(tmp_path, conf, starts):
    (tmp_path / "intro.mp4").write_bytes(b"x")
    plan = _plan({**_scene("i", "intro", 0, 4), "role": "intro"}, _scene("s1", "a", 0, 8))
    tl = publish_kit.build_timeline(plan, {"intro": {"file_path": str(tmp_path / "intro.mp4"), **conf}})
    assert tl[-1]["t0"] == starts


def test_a_4k_video_of_an_earlier_edit_is_not_used(tmp_path, monkeypatch):
    out = tmp_path / "outputs"
    out.mkdir()
    for module in (publish_kit, reels_maker):
        monkeypatch.setattr(module, "ffprobe_duration", lambda p: 60.0)  # same length, other scenes
    for name, at in (("final_4k.mp4", 1000), ("final_draft.mp4", 2000)):
        (out / name).write_bytes(b"x")
        os.utime(out / name, (at, at))
    for src, notes in (publish_kit.kit_video(tmp_path, [{"t1": 60.0}]), reels_maker.reel_source(tmp_path, "final")):
        assert src.name == "final_draft.mp4" and "older than the last draft" in notes[0]
    os.utime(out / "final_4k.mp4", (3000, 3000))
    for src, notes in (publish_kit.kit_video(tmp_path, [{"t1": 60.0}]), reels_maker.reel_source(tmp_path, "final")):
        assert src.name == "final_4k.mp4" and notes == []
