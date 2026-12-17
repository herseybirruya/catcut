"""renderer: a failed render never destroys the previous good output, never reports success and
never caches a broken chapter as complete. No FFmpeg needed: every encode call is stubbed and
writes a few bytes to the path it is given."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import renderer  # noqa: E402

SETTINGS = {"video": {"auto_exposure": False}, "audio": {"mastering_enabled": False}}


def _write(path, data=b"new"):
    Path(path).write_bytes(data)
    return True


@pytest.fixture
def project(tmp_path, monkeypatch):
    ws, out = tmp_path / "workspace", tmp_path / "workspace" / "outputs"
    (out / renderer.CACHE_DIR).mkdir(parents=True)
    index = {"clips": {}}
    for cid in ("a", "b"):
        src = tmp_path / f"{cid}.mp4"
        src.write_bytes(b"footage")
        index["clips"][cid] = {"path": str(src)}
    monkeypatch.setattr(renderer.shutil, "which", lambda name: name)
    monkeypatch.setattr(renderer, "_ENCODER", "libx264")
    monkeypatch.setattr(renderer, "_render_scene",
                        lambda src, start, length, dst, *a, **k: _write(dst) and length)
    monkeypatch.setattr(renderer, "_concat", lambda parts, dst: _write(dst))
    monkeypatch.setattr(renderer, "_run", lambda cmd: _write(cmd[-1]))
    monkeypatch.setattr(renderer, "_encode", lambda src, dst: _write(dst))
    monkeypatch.setattr(renderer, "_assemble", lambda chapters, dst, seg: _write(dst, b"final"))
    return ws, out, index


def _plan(ws, n_chapters, **scene):
    chapters = [{"chapter_id": i + 1,
                 "scenes": [{"scene_id": f"s{i + 1}", "clip_id": "ab"[i % 2], "start": 0.0,
                             "end": 2.0, "role": "a_roll", **scene}]}
                for i in range(n_chapters)]
    (ws / "edit_plan.json").write_text(json.dumps({"chapters": chapters}), encoding="utf-8")


def _old_render(out):
    """A previous good draft render (stale hashes, so every chapter is re-rendered)."""
    (out / renderer.CACHE_MANIFEST).write_text(json.dumps({
        "version": renderer.CACHE_VERSION, "draft_mode": True, "final": "old",
        "chapters": {"chapter_01": {"hash": "old"}, "chapter_02": {"hash": "old"}}}),
        encoding="utf-8")
    for p in (out / "chapter_01.mp4", out / "chapter_02.mp4", out / renderer.DRAFT_OUTPUT,
              out / renderer.CACHE_DIR / "chapter_01.wav", out / renderer.CACHE_DIR / "chapter_02.wav"):
        p.write_bytes(b"old good")


def _manifest(out):
    return json.loads((out / renderer.CACHE_MANIFEST).read_text(encoding="utf-8"))


def _lines(capsys, prefix):
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith(prefix)]


# render-1 + render-4: a failed re-render keeps the previous chapter files and final video
def test_failed_encode_keeps_previous_render_and_raises(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    _old_render(out)
    monkeypatch.setattr(renderer, "_encode", lambda src, dst: False)  # e.g. disk full
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    for p in (out / "chapter_01.mp4", out / "chapter_02.mp4", out / renderer.DRAFT_OUTPUT,
              out / renderer.CACHE_DIR / "chapter_01.wav"):
        assert p.read_bytes() == b"old good", p.name
    assert _lines(capsys, "[renderer] FAILED")


def test_missing_sources_keep_previous_render_and_raise(project, capsys):
    ws, out, index = project
    _plan(ws, 2)
    _old_render(out)
    for clip in index["clips"].values():  # external SSD unplugged
        Path(clip["path"]).unlink()
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / "chapter_01.mp4").read_bytes() == b"old good"
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"old good"
    assert _lines(capsys, "[renderer] FAILED")


# missed item + render-4: one failed chapter must not produce (and cache) a shortened final
def test_failed_chapter_does_not_write_a_shortened_final(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    _old_render(out)
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if "s2" in str(dst) else _write(dst) and length)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"old good"
    assert (out / "chapter_02.mp4").read_bytes() == b"old good"
    assert (out / "chapter_01.mp4").read_bytes() == b"new"  # the good chapter is still updated
    assert _lines(capsys, "[renderer] FAILED")


# render-2: a single-chapter project gets its final video
def test_single_chapter_project_writes_the_final(project, capsys):
    ws, out, index = project
    _plan(ws, 1)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"final"
    assert _manifest(out)["final"]
    capsys.readouterr()
    renderer.run(SETTINGS, {}, None, ws, index)  # unchanged: chapter and final come from cache
    assert f"{renderer.DRAFT_OUTPUT} cached (unchanged)" in capsys.readouterr().out


def test_one_chapter_takes_its_space_only_once(tmp_path, monkeypatch):
    chapter, whole, again = tmp_path / "chapter_01_4k.mp4", tmp_path / "final_4k.mp4", tmp_path / "again.mp4"
    chapter.write_bytes(b"video")
    os.utime(chapter, (1, 1))
    assert renderer._assemble([(chapter, None)], whole, tmp_path) and whole.samefile(chapter)
    assert whole.stat().st_mtime > time.time() - 60  # newer than the plan: the video is up to date
    (tmp_path / "new.mp4").write_bytes(b"next")      # a new chapter never changes the finished video
    assert renderer._move(tmp_path / "new.mp4", chapter) and whole.read_bytes() == b"video"

    def no_links(*a):
        raise OSError("not supported")               # e.g. an external exFAT disk
    monkeypatch.setattr(renderer.os, "link", no_links)
    monkeypatch.setattr(renderer, "_run", lambda cmd: _write(cmd[-1]))
    assert renderer._assemble([(chapter, chapter)], again, tmp_path) and not again.samefile(chapter)


# render-3: a chapter that lost one of its scenes is not written and not cached
def test_chapter_with_a_lost_scene_keeps_the_old_chapter(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    plan["chapters"][0]["scenes"].append({"scene_id": "s1b", "clip_id": "b", "start": 0.0,
                                         "end": 2.0, "role": "a_roll"})
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    _old_render(out)
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if "s1b" in str(dst) else _write(dst) and length)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / "chapter_01.mp4").read_bytes() == b"old good"
    assert _manifest(out)["chapters"]["chapter_01"]["hash"] == "old"
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"old good"


# render-1: an unplugged drive does not throw away the cache of the good render
def test_render_survives_unplugged_sources(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    renderer.run(SETTINGS, {}, None, ws, index)
    srcs = [Path(c["path"]) for c in index["clips"].values()]
    for p in srcs:
        p.rename(p.with_suffix(".away"))
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    for p in srcs:
        p.with_suffix(".away").rename(p)
    calls = []
    monkeypatch.setattr(renderer, "_render_scene", lambda *a, **k: calls.append(a))
    capsys.readouterr()
    renderer.run(SETTINGS, {}, None, ws, index)
    assert not calls
    assert f"{renderer.DRAFT_OUTPUT} cached (unchanged)" in capsys.readouterr().out


def test_successful_render_replaces_the_old_files(project, capsys):
    ws, out, index = project
    _plan(ws, 2)
    _old_render(out)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / "chapter_02.mp4").read_bytes() == b"new"
    assert (out / renderer.CACHE_DIR / "chapter_02.wav").read_bytes() == b"new"
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"final"
    assert not _lines(capsys, ("[renderer] FAILED", "[renderer] WARNING"))


# render-4: a failed final assemble is reported and keeps the old final
def test_failed_assemble_keeps_old_final_and_raises(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    _old_render(out)
    monkeypatch.setattr(renderer, "_assemble", lambda chapters, dst, seg: False)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"old good"
    assert _lines(capsys, "[renderer] FAILED")


def test_missing_ffmpeg_raises(project, monkeypatch):
    ws, out, index = project
    _plan(ws, 1)
    monkeypatch.setattr(renderer.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)


# render-3: a degraded chapter (mastering failed) is written, warned about, but never cached
def test_degraded_chapter_is_written_but_not_cached(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 1)
    settings = {**SETTINGS, "audio": {"mastering_enabled": True}}
    monkeypatch.setattr(renderer, "_master", lambda video, lufs, dst: False)
    renderer.run(settings, {}, None, ws, index)  # usable output: no exception
    assert (out / "chapter_01.mp4").read_bytes() == b"new"
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"final"
    man = _manifest(out)
    assert "chapter_01" not in man["chapters"] and not man["final"]
    assert _lines(capsys, "[renderer] WARNING")

    monkeypatch.setattr(renderer, "_master", lambda video, lufs, dst: _write(dst))
    renderer.run(settings, {}, None, ws, index)
    out_text = capsys.readouterr().out
    assert "cached (unchanged)" not in out_text  # chapter AND final are rebuilt
    assert _manifest(out)["chapters"]["chapter_01"]["hash"] and _manifest(out)["final"]


def test_overlay_fallback_is_not_cached(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 1, overlays=[{"clip_id": "b", "clip_start": 0.0, "offset_sec": 0.5, "duration": 1.0}])
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if a[7] else _write(dst) and length)  # overlays fail
    renderer.run(SETTINGS, {}, None, ws, index)
    assert "chapter_01" not in _manifest(out)["chapters"]
    assert _lines(capsys, "[renderer] WARNING")


# render-10: a missing overlay source or music file is logged
def test_missing_overlay_source_is_logged(project, capsys):
    ws, out, index = project
    _plan(ws, 1, overlays=[{"clip_id": "gone", "clip_start": 0.0, "offset_sec": 0.5,
                            "duration": 1.0}])
    renderer.run(SETTINGS, {}, None, ws, index)
    assert any("gone" in ln for ln in _lines(capsys, "[renderer] WARNING"))


def test_missing_music_file_is_logged(tmp_path, capsys):
    (tmp_path / "audio_plan.json").write_text(
        json.dumps({"tracks": [{"track": str(tmp_path / "moved.mp3")}]}), encoding="utf-8")
    assert renderer._load_tracks(tmp_path) == []
    assert any("moved.mp3" in ln for ln in _lines(capsys, "[renderer] WARNING"))


# first render: nothing to protect, so one lost scene costs a warning, not the whole draft
def test_first_render_with_a_lost_scene_still_writes_a_draft(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    plan["chapters"][0]["scenes"].append({"scene_id": "s1b", "clip_id": "b", "start": 0.0,
                                         "end": 2.0, "role": "a_roll"})
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if "s1b" in str(dst) else _write(dst) and length)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"final"
    assert "chapter_01" not in _manifest(out)["chapters"]  # redone on the next run
    assert any("s1b" in ln for ln in _lines(capsys, "[renderer] WARNING: rendered without"))


# after a draft <-> 4K switch the chapter files are gone, but the old final is still worth keeping
def test_lost_scene_does_not_replace_a_good_final_without_chapter_files(project, monkeypatch):
    ws, out, index = project
    _plan(ws, 1)
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    plan["chapters"][0]["scenes"].append({"scene_id": "s1b", "clip_id": "b", "start": 0.0,
                                         "end": 2.0, "role": "a_roll"})
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    (out / renderer.DRAFT_OUTPUT).write_bytes(b"old good")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if "s1b" in str(dst) else _write(dst) and length)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"old good"


# a draft that was written without a scene is not "a good render to protect" on the next run
def test_degraded_draft_can_be_rendered_again(project, monkeypatch, capsys):
    ws, out, index = project
    _plan(ws, 2)
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    plan["chapters"][0]["scenes"].append({"scene_id": "s1b", "clip_id": "b", "start": 0.0,
                                         "end": 2.0, "role": "a_roll"})
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if "s1b" in str(dst) else _write(dst) and length)
    renderer.run(SETTINGS, {}, None, ws, index)
    renderer.run(SETTINGS, {}, None, ws, index)  # same lost scene: still a warning, no raise
    assert (out / renderer.DRAFT_OUTPUT).read_bytes() == b"final"
    monkeypatch.setattr(renderer, "_render_scene",
                        lambda src, start, length, dst, *a, **k: _write(dst) and length)
    renderer.run(SETTINGS, {}, None, ws, index)  # the scene is back: now a complete render...
    monkeypatch.setattr(renderer, "_render_scene", lambda *a, **k: None)
    plan["chapters"][0]["scenes"][0]["end"] = 1.5
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(RuntimeError):  # ...which is protected again
        renderer.run(SETTINGS, {}, None, ws, index)


# render-9 + boru-hatti-15: luma is measured once per clip, whoever runs the renderer
def test_luma_is_kept_on_disk_without_touching_other_index_data(project, monkeypatch):
    ws, out, index = project
    _plan(ws, 2)
    disk = {"clips": {c: {**v, "tags": ["#yeni"]} for c, v in index["clips"].items()}, "note": "ö"}
    (ws / "media_index.json").write_text(json.dumps(disk), encoding="utf-8")
    measured = []
    monkeypatch.setattr(renderer, "_measure_luma", lambda p: measured.append(p) or 120.0)
    settings = {**SETTINGS, "video": {"auto_exposure": True}}
    renderer.run(settings, {}, None, ws, index)  # its in-memory index has no tags

    saved = json.loads((ws / "media_index.json").read_text(encoding="utf-8"))
    assert saved["clips"]["a"].pop("luma")["yavg"] == 120.0 and saved["clips"]["b"].pop("luma")
    assert saved == disk
    measured.clear()
    renderer.run(settings, {}, None, ws, json.loads(
        (ws / "media_index.json").read_text(encoding="utf-8")))
    assert not measured


# render-11: every song is decoded once, and beds no chapter uses any more are dropped
@pytest.fixture
def music(project, tmp_path, monkeypatch):
    """Three songs, stubbed audio tools. Returns (song paths, list of decoded bed files)."""
    ws, _, _ = project
    songs = [tmp_path / f"song{i}.mp3" for i in range(3)]
    for s in songs:
        s.write_bytes(b"song")
    (ws / "audio_plan.json").write_text(
        json.dumps({"tracks": [{"track": str(s)} for s in songs]}), encoding="utf-8")
    decoded = []

    def run(cmd):
        if "bed_" in str(cmd[-1]):
            decoded.append(Path(cmd[1]).name)
        return _write(cmd[-1])
    monkeypatch.setattr(renderer, "_run", run)
    monkeypatch.setattr(renderer, "_duration", lambda p: 60.0)
    monkeypatch.setattr(renderer, "_detect_silence", lambda t: (0.0, 0.0))
    monkeypatch.setattr(renderer, "_loudness", lambda inputs: -20.0)
    return songs, decoded


def test_song_is_decoded_once_across_renders(project, music):
    ws, out, index = project
    songs, decoded = music
    _plan(ws, 2)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert sorted(decoded) == ["song0.mp3", "song1.mp3"]
    decoded.clear()
    _plan(ws, 2, mute_original_audio=True, role="b_roll")  # both chapters re-render
    renderer.run(SETTINGS, {}, None, ws, index)
    assert decoded == []

    songs[1].write_bytes(b"another song under the same name")
    renderer.run(SETTINGS, {}, None, ws, index)
    assert decoded == ["song1.mp3"]
    beds = list((out / renderer.CACHE_DIR).glob("bed_*"))
    assert len(beds) == 2  # the bed of the replaced file is gone, the cached chapter kept its own


def test_interrupted_decode_is_not_taken_for_a_finished_bed(project, music, monkeypatch):
    ws, out, index = project
    _plan(ws, 1)
    ok = renderer._run
    monkeypatch.setattr(renderer, "_run", lambda cmd: ok(cmd) and "bed_" not in str(cmd[-1]))
    renderer.run(SETTINGS, {}, None, ws, index)  # half a file was written, then ffmpeg failed
    assert not list((out / renderer.CACHE_DIR).glob("bed_*"))


# render-8: intermediates go as soon as nothing needs them, so a long 4K render fits the disk
def test_intermediates_are_deleted_while_rendering(project, music, monkeypatch):
    ws, out, index = project
    _plan(ws, 2)
    seg = out / ".segments"
    names = lambda: sorted(p.name for p in seg.iterdir())
    seen = {}
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        seen.setdefault(dst.name, names()) and None or _write(dst) and length)
    monkeypatch.setattr(renderer, "_dialogue_lufs", lambda parts, *a:
                        all(p.is_file() for p in parts) and -20.0)
    monkeypatch.setattr(renderer, "_master", lambda video, lufs, dst:
                        seen.setdefault("master", names()) and _write(dst))
    monkeypatch.setattr(renderer, "_encode", lambda src, dst:
                        seen.setdefault("encode", names()) and _write(dst))
    renderer.run({**SETTINGS, "audio": {"mastering_enabled": True}}, {}, None, ws, index)
    assert seen["master"] == ["chapter_01_mix.mov"]  # scene parts and the unmixed cut are gone
    assert seen["encode"] == ["chapter_01.wav", "chapter_01_master.mov"]
    assert seen["s2.mov"] == []  # nothing of chapter 1 is left


def test_intermediates_of_a_failed_chapter_are_deleted(project, monkeypatch):
    ws, out, index = project
    _plan(ws, 2)
    seen = {}

    def scene(src, start, length, dst, *a, **k):
        seen[dst.name] = sorted(p.name for p in dst.parent.iterdir())
        return _write(dst) and length
    monkeypatch.setattr(renderer, "_render_scene", scene)
    monkeypatch.setattr(renderer, "_concat", lambda parts, dst: False)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert seen["s2.mov"] == []


# render-5: draft and 4K keep their own chapter caches
FINAL = {**SETTINGS, "renderer": {"draft_mode": False, "final_resolution": "2160p"}}


@pytest.fixture
def rendered(monkeypatch):
    """Names of the scenes that were really rendered since the last .clear()."""
    calls = []
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        calls.append(dst.stem) or _write(dst) and length)
    return calls


def _edit(ws, change):
    plan = json.loads((ws / "edit_plan.json").read_text(encoding="utf-8"))
    change(plan["chapters"])
    (ws / "edit_plan.json").write_text(json.dumps(plan), encoding="utf-8")


def test_draft_edit_after_a_4k_render_only_costs_the_edited_chapter(project, rendered):
    ws, out, index = project
    _plan(ws, 2)
    renderer.run(SETTINGS, {}, None, ws, index)
    renderer.run(FINAL, {}, None, ws, index)
    assert {p.name for p in out.glob("*.mp4")} == {
        "chapter_01.mp4", "chapter_02.mp4", "chapter_01_4k.mp4", "chapter_02_4k.mp4",
        renderer.DRAFT_OUTPUT, renderer.FINAL_OUTPUT}
    _edit(ws, lambda chs: chs[1]["scenes"][0].update(end=1.5))
    for settings in (SETTINGS, FINAL):
        rendered.clear()
        renderer.run(settings, {}, None, ws, index)
        assert rendered == ["s2"]
        rendered.clear()
        renderer.run(settings, {}, None, ws, index)
        assert rendered == []


def test_chapter_files_do_not_pile_up(project, rendered):
    ws, out, index = project
    _plan(ws, 3)
    renderer.run(SETTINGS, {}, None, ws, index)
    renderer.run(FINAL, {}, None, ws, index)
    _edit(ws, lambda chs: chs.pop(1))
    renderer.run(SETTINGS, {}, None, ws, index)
    left = lambda: sorted(p.stem for p in [*out.glob("chapter_*.mp4"),
                                           *(out / renderer.CACHE_DIR).glob("chapter_*.wav")])
    four_k = ["chapter_01_4k", "chapter_02_4k", "chapter_03_4k"]  # Undo can still bring it back
    assert left() == sorted(["chapter_01", "chapter_03", *four_k] * 2)
    renderer.run(FINAL, {}, None, ws, index)
    assert left() == sorted(["chapter_01", "chapter_03", "chapter_01_4k", "chapter_03_4k"] * 2)


def test_4k_chapters_of_an_older_version_are_adopted(project, rendered):
    ws, out, index = project
    _plan(ws, 2)
    renderer.run(FINAL, {}, None, ws, index)
    # the old layout: one cache for both modes, 4K chapters under the plain names
    man = json.loads((out / renderer.CACHE_MANIFEST_4K).read_text(encoding="utf-8"))
    man["chapters"] = {k.replace("_4k", ""): v for k, v in man["chapters"].items()}
    man["degraded"] = [renderer.DRAFT_OUTPUT]
    (out / renderer.CACHE_MANIFEST).write_text(json.dumps(man), encoding="utf-8")
    (out / renderer.CACHE_MANIFEST_4K).unlink()
    for p in [*out.glob("chapter_*_4k.mp4"), *(out / renderer.CACHE_DIR).glob("chapter_*_4k.wav")]:
        p.rename(p.with_name(p.name.replace("_4k", "")))
    renderer.run(SETTINGS, {}, None, ws, index)  # a draft first: must not eat the 4K files
    rendered.clear()
    renderer.run(FINAL, {}, None, ws, index)
    assert rendered == []


# render-7: removing / reordering chapters leaves the music and brightness of the others alone
def test_removed_or_moved_chapter_does_not_rerender_the_others(project, music, rendered,
                                                               monkeypatch):
    ws, out, index = project
    monkeypatch.setattr(renderer, "_measure_luma",
                        lambda p: {"a": 105.0, "b": 130.0}[Path(p).stem])
    settings = {**SETTINGS, "video": {"auto_exposure": True}}
    _plan(ws, 4)
    renderer.run(settings, {}, None, ws, index)
    rendered.clear()
    _edit(ws, lambda chs: chs.pop(1))  # an "a" "a" "b" plan is left: its own median is 105
    renderer.run(settings, {}, None, ws, index)
    assert rendered == []
    _edit(ws, lambda chs: chs.insert(0, chs.pop(1)))
    renderer.run(settings, {}, None, ws, index)
    assert rendered == []


def test_exposure_reference_is_the_median_of_the_whole_footage(monkeypatch, tmp_path):
    luma = {"a": 100.0, "b": 120.0, "c": 130.0, "n": 110.0}
    index = {"clips": {}}
    for c in luma:
        (tmp_path / c).write_bytes(b"x")
        index["clips"][c] = {"path": str(tmp_path / c), "duration": 10.0}
    index["clips"]["n"].update(tags=["night"], duration=500.0)
    monkeypatch.setattr(renderer, "_measure_luma", lambda p: luma[Path(p).name])
    plan = [{"scenes": [{"clip_id": "a", "start": 0, "end": 2}, {"clip_id": "n", "start": 0, "end": 2}]}]
    eqs, ref, protected = renderer._exposure_plan(plan, index)
    assert ref == 120.0 and list(eqs) == ["a"] and protected == {"n"}


# colour looks (visuals.lut_preset)
def _filters(ws, index, monkeypatch, settings):
    """{scene file: (exposure/look filter, [overlay filters])} of one render."""
    seen = {}
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        seen.update({dst.stem: (a[8], [o[4] for o in a[7]])})
                        or _write(dst) and length)
    renderer.run(settings, {}, None, ws, index)
    return seen


def test_look_is_applied_to_footage_only_and_is_part_of_the_cache(project, tmp_path, monkeypatch,
                                                                  capsys):
    ws, out, index = project
    for name in ("intro.mp4", "meme.mp4"):
        (tmp_path / name).write_bytes(b"x")
    _plan(ws, 1, overlays=[{"clip_id": "b", "clip_start": 0.0, "offset_sec": 0.5, "duration": 1.0}],
          meme_after={"file": str(tmp_path / "meme.mp4")})
    _edit(ws, lambda chs: chs[0]["scenes"].insert(0, {
        "scene_id": "in", "clip_id": "intro", "start": 0.0, "end": 2.0, "role": "intro"}))
    monkeypatch.setattr(renderer, "_duration", lambda p: 2.0)
    monkeypatch.setattr(renderer, "_has_audio", lambda p: False)
    base = {**SETTINGS, "intro": {"file_path": str(tmp_path / "intro.mp4")}}
    assert _filters(ws, index, monkeypatch, base) == {"in": ("", []), "s1": ("", [""]),
                                                      "s1_meme": ("", [])}
    warm = {**base, "visuals": {"lut_preset": "warm_sunset"}}
    vf = renderer.LOOKS["warm_sunset"]["filter"]
    # intro and meme do not depend on the look: they even come from the scene cache
    assert _filters(ws, index, monkeypatch, warm) == {"s1": (vf, [vf])}
    assert _filters(ws, index, monkeypatch, warm) == {}  # cached
    capsys.readouterr()
    odd = {**base, "visuals": {"lut_preset": "no_such_look"}}
    assert _filters(ws, index, monkeypatch, odd) == {"s1": ("", [""])}
    assert any("no_such_look" in ln for ln in _lines(capsys, "[renderer] WARNING"))
    assert _filters(ws, index, monkeypatch, base) == {}  # unknown = none: same cache key


def test_look_follows_the_exposure_correction(project, monkeypatch):
    ws, out, index = project
    _plan(ws, 1)
    monkeypatch.setattr(renderer, "_exposure_plan", lambda *a: ({"a": "eq=gamma=1.1"}, 120.0, set()))
    got = _filters(ws, index, monkeypatch, {"video": {"auto_exposure": True}, "audio": SETTINGS["audio"],
                                            "visuals": {"lut_preset": "soft_film"}})
    assert got["s1"][0] == "eq=gamma=1.1," + renderer.LOOKS["soft_film"]["filter"]


def test_shipped_settings_use_a_known_look_that_changes_nothing():
    settings = json.loads((renderer.ROOT / "settings.json").read_text(encoding="utf-8"))
    assert renderer.LOOKS[settings["visuals"]["lut_preset"]]["filter"] == ""


# scene cache: an edit only re-renders the scenes it touches
def _many(ws, n=3, **scene):
    """One chapter of n scenes, s0..s<n-1>."""
    scenes = [{"scene_id": f"s{i}", "clip_id": "ab"[i % 2], "start": float(i), "end": i + 2.0,
               "role": "a_roll", **scene} for i in range(n)]
    (ws / "edit_plan.json").write_text(
        json.dumps({"chapters": [{"chapter_id": 1, "scenes": scenes}]}), encoding="utf-8")


def _scenes_dir(out):
    return out / renderer.CACHE_DIR / renderer.SCENE_DIR


def test_edit_only_renders_the_changed_scene(project, rendered, monkeypatch):
    ws, out, index = project
    joined = []
    monkeypatch.setattr(renderer, "_concat", lambda parts, dst: joined.append(
        [p.is_file() for p in parts]) or _write(dst))
    _many(ws)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s0", "s1", "s2"]
    rendered.clear()
    _edit(ws, lambda chs: chs[0]["scenes"][1].update(end=2.5))
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s1"] and joined == [[True] * 3] * 2
    assert len(list(_scenes_dir(out).iterdir())) == 3  # the replaced part is gone


@pytest.mark.parametrize("change", [
    {"start": 0.5}, {"effects": ["punch_in"]}, {"role": "b_roll", "mute_original_audio": True},
    {"overlays": [{"clip_id": "b", "clip_start": 0.0, "offset_sec": 0.5, "duration": 1.0}]}])
def test_every_scene_input_is_part_of_its_key(project, music, rendered, change):
    ws, out, index = project
    _many(ws, end=4.0)
    renderer.run(SETTINGS, {}, None, ws, index)
    rendered.clear()
    _edit(ws, lambda chs: chs[0]["scenes"][0].update(change))
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s0"]


def test_settings_and_footage_changes_render_the_scenes_again(project, rendered, monkeypatch):
    ws, out, index = project
    _many(ws)
    renderer.run(SETTINGS, {}, None, ws, index)
    Path(index["clips"]["b"]["path"]).write_bytes(b"exported again")
    for settings, expect in ((SETTINGS, ["s1"]),
                             ({**SETTINGS, "renderer": {"fps": 25}}, ["s0", "s1", "s2"]),
                             ({**SETTINGS, "visuals": {"lut_preset": "soft_film"}}, ["s0", "s1", "s2"])):
        rendered.clear()
        renderer.run(settings, {}, None, ws, index)
        assert rendered == expect
    monkeypatch.setattr(renderer, "_ENCODER", "h264_videotoolbox")
    rendered.clear()
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s0", "s1", "s2"]


def test_meme_parts_are_reused_and_replaced_files_are_not(project, rendered, tmp_path, monkeypatch):
    ws, out, index = project
    monkeypatch.setattr(renderer, "_duration", lambda p: 2.0)
    monkeypatch.setattr(renderer, "_has_audio", lambda p: False)
    meme, image = tmp_path / "m.mp4", tmp_path / "i.png"
    meme.write_bytes(b"meme")
    image.write_bytes(b"image")
    _many(ws)
    _edit(ws, lambda chs: [chs[0]["scenes"][0].update(meme_after=str(meme)),
                           chs[0]["scenes"][1].update(meme_after=str(image))])
    renderer.run(SETTINGS, {}, None, ws, index)
    for change, expect in ((lambda: None, ["s2"]), (lambda: meme.write_bytes(b"other"), ["s0_meme", "s2"]),
                           (lambda: image.write_bytes(b"other"), ["s1", "s2"])):
        rendered.clear()
        change()
        _edit(ws, lambda chs: chs[0]["scenes"][2].update(end=chs[0]["scenes"][2]["end"] - 0.1))
        renderer.run(SETTINGS, {}, None, ws, index)
        assert sorted(rendered) == expect


def test_fallback_and_broken_parts_are_not_cached(project, monkeypatch):
    ws, out, index = project
    _many(ws, 2)
    _edit(ws, lambda chs: chs[0]["scenes"][0].update(
        overlays=[{"clip_id": "b", "clip_start": 0.0, "offset_sec": 0.5, "duration": 1.0}]))

    def scene(src, start, length, dst, *a, **k):
        _write(dst)  # ffmpeg leaves half a file behind when it fails
        return None if a[7] or dst.stem == "s1" else length
    monkeypatch.setattr(renderer, "_render_scene", scene)
    renderer.run(SETTINGS, {}, None, ws, index)  # s0 without its overlay, s1 lost
    assert list(_scenes_dir(out).iterdir()) == []


def test_parts_of_cached_chapters_stay_and_removed_ones_go(project, rendered):
    ws, out, index = project
    _plan(ws, 3)
    renderer.run(SETTINGS, {}, None, ws, index)
    _edit(ws, lambda chs: chs.pop(1))
    renderer.run(SETTINGS, {}, None, ws, index)  # both others come from the chapter cache
    assert len(list(_scenes_dir(out).iterdir())) == 2
    rendered.clear()
    _edit(ws, lambda chs: chs[0]["scenes"].append({**chs[0]["scenes"][0], "scene_id": "new",
                                                   "end": 1.0}))
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["new"]


def test_unchanged_video_counts_as_up_to_date(project, rendered):
    ws, out, index = project
    _many(ws, 1)
    renderer.run(SETTINGS, {}, None, ws, index)
    os.utime(out / "final_draft.mp4", (1, 1))  # e.g. an undone edit: the plan file is newer
    renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / "final_draft.mp4").stat().st_mtime > 1


def test_4k_scene_parts_are_not_kept(project, rendered):
    ws, out, index = project
    _many(ws)
    renderer.run(FINAL, {}, None, ws, index)
    assert not _scenes_dir(out).exists()


def test_parts_that_cannot_be_joined_are_rendered_again(project, rendered, monkeypatch):
    ws, out, index = project
    _many(ws)
    join = renderer._concat
    monkeypatch.setattr(renderer, "_concat", lambda parts, dst: False)  # e.g. a damaged part
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    rendered.clear()
    monkeypatch.setattr(renderer, "_concat", join)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s0", "s1", "s2"]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("damage", [lambda d: b"", lambda d: d[:len(d) // 2]])
def test_a_damaged_part_is_never_joined_into_a_shorter_video(tmp_path, damage):
    parts = [tmp_path / f"s{i}.mov" for i in range(3)]
    for p in parts:
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=30:d=1",
                        "-f", "lavfi", "-i", "sine=r=48000:d=1", "-c:a", "pcm_s16le", str(p)], check=True)
    assert renderer._concat(parts, tmp_path / "ok.mov")
    parts[1].write_bytes(damage(parts[1].read_bytes()))
    assert not renderer._concat(parts, tmp_path / "bad.mov")


def test_voice_distort_cuts_off_the_uninitialised_start_of_vibrato():
    chain = renderer.VOICE_DISTORT.split(",")
    i = next(n for n, f in enumerate(chain) if f.startswith("vibrato"))
    assert chain[i - 1] == "adelay=20:all=1" and chain[i + 1] == "atrim=start=0.02"


def test_parts_of_a_chapter_that_cannot_be_encoded_are_rendered_again(project, rendered, monkeypatch):
    ws, out, index = project
    _many(ws)
    encode = renderer._encode
    monkeypatch.setattr(renderer, "_encode", lambda *a, **k: False)
    with pytest.raises(RuntimeError):
        renderer.run(SETTINGS, {}, None, ws, index)
    rendered.clear()
    monkeypatch.setattr(renderer, "_encode", encode)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert rendered == ["s0", "s1", "s2"]


# on-screen text: scene["caption"] = {"text", "style": "title" | "price"}
CAPTION = {"text": "Kaş'ta gün batımı", "style": "title"}


@pytest.fixture
def captions(project, monkeypatch):
    """(scene, caption passed to ffmpeg) of every rendered scene; a font is always found."""
    calls = []
    monkeypatch.setattr(renderer, "_caption_font", lambda text: "font.ttf")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        calls.append((dst.stem, k.get("caption"))) or _write(dst) and length)
    return calls


def test_caption_only_renders_its_own_scene_again(project, captions):
    ws, out, index = project
    _many(ws)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert captions == [("s0", None), ("s1", None), ("s2", None)]
    for change in (CAPTION, {**CAPTION, "style": "price"}, {**CAPTION, "text": "Başka"}, None):
        captions.clear()
        _edit(ws, lambda chs: chs[0]["scenes"][1].update(caption=change))
        renderer.run(SETTINGS, {}, None, ws, index)
        assert captions == [("s1", change and (change["text"], change["style"], "font.ttf"))]


@pytest.mark.parametrize("caption, expect", [
    (None, None), ({}, None), ({"text": "  "}, None), ("text", None), ({"text": 5}, None),
    ({"text": " iki\n  satır "}, ("iki satır", "title")),
    ({"text": "S\u0327", "style": "price"}, ("\u015e", "price")),  # decomposed, as macOS has it
    ({"text": "x" * 99, "style": "neon"}, ("x" * 80, "title"))])
def test_caption_is_cleaned(caption, expect):
    assert renderer._scene_caption({"scene_id": "s", "role": "a_roll", "caption": caption}) == expect


def test_intro_and_outro_have_no_caption():
    for role in ("intro", "outro"):
        assert renderer._scene_caption({"role": role, "clip_id": "x", "caption": CAPTION}) is None
        assert renderer._scene_caption({"clip_id": role, "caption": CAPTION}) is None


def test_no_font_or_pillow_renders_without_the_caption(project, captions, monkeypatch, capsys):
    ws, out, index = project
    monkeypatch.setattr(renderer, "_caption_font", lambda text: None)
    _many(ws, 2, caption=CAPTION)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert captions == [("s0", None), ("s1", None)]
    assert "rendered without: caption on s0; caption on s1" in capsys.readouterr().out
    captions.clear()
    monkeypatch.setattr(renderer, "_caption_font", lambda text: "font.ttf")  # Pillow installed
    renderer.run(SETTINGS, {}, None, ws, index)
    assert [c is not None for _, c in captions] == [True, True]


def test_failed_caption_does_not_lose_the_scene(project, monkeypatch, capsys):
    ws, out, index = project
    monkeypatch.setattr(renderer, "_caption_font", lambda text: "font.ttf")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if k.get("caption") else _write(dst) and length)
    _many(ws, 1, caption=CAPTION)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert "rendered without: caption on s0" in capsys.readouterr().out


def _graph(monkeypatch, length, **kw):
    cmds = []
    monkeypatch.setattr(renderer, "_run", lambda cmd: cmds.append([str(c) for c in cmd]) or True)
    monkeypatch.setattr(renderer, "_has_audio", lambda p: True)
    monkeypatch.setattr(renderer, "_cfr_args", lambda: [])
    monkeypatch.setattr(renderer, "_ENCODER", "libx264")
    monkeypatch.setattr(renderer, "_caption_image", lambda *a: (7, 9))
    assert renderer._render_scene("a.mp4", 0.0, length, Path("s.mov"), 640, 360, 30, "8M", **kw)
    return cmds[0][cmds[0].index("-filter_complex") + 1]


@pytest.mark.parametrize("length, window", [(10.0, "0.300,4.300"), (3.0, "0.300,2.700")])
def test_caption_timing_and_place_above_everything(monkeypatch, length, window):
    g = _graph(monkeypatch, length, caption=("x", "title", "f"), effects=("punch_in",),
               stickers=[("i.png", 1.0, 1.0)], sfx=("x.mp3", 1.0, 0.0)).split(";")
    i = next(n for n, f in enumerate(g) if f"overlay=x=7:y=9:eof_action=pass:enable='between(t,{window})'" in f)
    assert g[i].startswith("[st0]")  # on top of the image meme, which is on top of the effects
    assert g[i + 1].startswith("[cap]tpad")


def test_scene_too_short_for_a_caption_is_rendered_plain(monkeypatch):
    plain = _graph(monkeypatch, 0.8)
    assert _graph(monkeypatch, 0.8, caption=("x", "title", "f")) == plain


@pytest.mark.parametrize("w, h", [(640, 360), (3840, 2160), (360, 640)])
@pytest.mark.parametrize("text", ["ĞÜŞİÖÇğüşıöç", "Uzun bir başlık " * 5])
def test_caption_image_fits_and_keeps_its_proportions(tmp_path, w, h, text):
    image = pytest.importorskip("PIL.Image")
    font = renderer._caption_font(text)
    if not font:
        pytest.skip("no font on this machine")
    for style in ("title", "price"):
        x, y = renderer._caption_image((text.strip(), style, font), tmp_path / "c.png", w, h)
        cw, ch = image.open(tmp_path / "c.png").size
        assert x >= 0 and y >= 0 and x + cw <= w and y + ch <= h
        if style == "title":
            assert abs(x + cw / 2 - w / 2) <= w * 0.02
            assert y == round(h * 0.12) and y + ch <= h * 0.5
        else:
            assert x > w * 0.3 and x + cw >= w * 0.9 and y + ch <= h * 0.2


# cat_walk effect: the mascot crosses the bottom of the picture
def test_cat_walks_through_the_middle_of_the_scene_above_everything(monkeypatch):
    cat = renderer._cat_frames()
    assert len(cat) == 12  # shipped in assets/mascot
    for length, off, dur in ((10.0, 2.5, 5.0), (3.0, 0.0, 3.0)):
        g = _graph(monkeypatch, length, caption=("x", "title", "f"), cat=cat,
                   effects=("punch_in", "bw_dramatic")).split(";")
        i = next(n for n, f in enumerate(g) if "[kitty]overlay" in f)
        assert g[i].startswith("[cap]") and g[i + 1].startswith("[cat]tpad")
        assert f"x='-w+(W+w)*(t-{off:.3f})/{dur:.3f}':y=H-h" in g[i]
        assert f"between(t,{off:.3f},{off + dur:.3f})" in g[i]


def test_empty_plan_keeps_the_finished_videos(project):
    ws, out, index = project
    for name in ("chapter_01.mp4", "final_draft.mp4"):
        _write(out / name)
    _many(ws, 1)
    _edit(ws, lambda chs: chs.clear())
    with pytest.raises(RuntimeError, match="no scene"):
        renderer.run(SETTINGS, {}, None, ws, index)
    assert (out / "chapter_01.mp4").is_file() and (out / "final_draft.mp4").is_file()


def test_paw_presses_the_like_button_in_the_corner(monkeypatch):
    like = renderer._like_file()
    assert like  # shipped in assets/mascot
    for length, off, speed in ((10.0, 3.75, 1), (2.0, 0.0, 0.8)):  # a short scene: played faster
        g = _graph(monkeypatch, length, cat=renderer._cat_frames(), like=like).split(";")
        i = next(n for n, f in enumerate(g) if "[paw]overlay=x=W-w:y=H-h" in f)
        assert g[i].startswith("[cat]") and g[i + 1].startswith("[like]tpad")
        assert f"*{speed:.4f}+{off:.3f}/TB" in g[i - 1]


def test_image_meme_leaves_the_corner_to_the_paw(monkeypatch):
    meme = [("m.png", 1.0, 2.0)]
    assert "overlay=x=W-w-" in _graph(monkeypatch, 5.0, stickers=meme)
    assert "overlay=x=W-w-(W-w-" in _graph(monkeypatch, 5.0, stickers=meme, like=renderer._like_file())


def test_missing_paw_is_said_and_the_scene_stays(project, tmp_path, monkeypatch, capsys):
    ws, out, index = project
    calls = []
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        calls.append(k.get("like")) or _write(dst) and length)
    monkeypatch.setattr(renderer, "MASCOT_DIR", tmp_path / "mascot")
    _many(ws, 1, effects=["cat_like"])
    renderer.run(SETTINGS, {}, None, ws, index)
    assert calls == [None] and "rendered without: cat_like on s0" in capsys.readouterr().out
    (tmp_path / "mascot").mkdir()
    (tmp_path / "mascot" / "like.apng").write_bytes(b"paw")
    renderer.run(SETTINGS, {}, None, ws, index)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert calls == [None, tmp_path / "mascot" / "like.apng"]


def test_cat_walk_is_cached_and_follows_its_drawings(project, tmp_path, monkeypatch, capsys):
    ws, out, index = project
    calls = []
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        calls.append((dst.stem, len(k.get("cat", ())))) or _write(dst) and length)
    monkeypatch.setattr(renderer, "MASCOT_DIR", tmp_path / "mascot")
    _many(ws, 2)
    _edit(ws, lambda chs: chs[0]["scenes"][0].update(effects=["cat_walk"]))
    renderer.run(SETTINGS, {}, None, ws, index)
    assert calls == [("s0", 0), ("s1", 0)]  # no drawings: the scene is still there
    assert "rendered without: cat_walk on s0" in capsys.readouterr().out
    (tmp_path / "mascot").mkdir()
    for data in (b"cat", b"new drawing"):
        for i in range(12):
            (tmp_path / "mascot" / f"walk_{i:02d}.png").write_bytes(data)
        calls.clear()
        renderer.run(SETTINGS, {}, None, ws, index)
        renderer.run(SETTINGS, {}, None, ws, index)
        assert calls == [("s0", 12)]


def test_failed_cat_does_not_lose_the_scene(project, monkeypatch, capsys):
    ws, out, index = project
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if k.get("cat") else _write(dst) and length)
    _many(ws, 1, effects=["cat_walk"])
    renderer.run(SETTINGS, {}, None, ws, index)
    assert "rendered without: cat_walk on s0" in capsys.readouterr().out


def test_failed_caption_keeps_the_effects_of_its_scene(project, monkeypatch, capsys):
    ws, out, index = project
    done = []
    monkeypatch.setattr(renderer, "_caption_font", lambda text: "font.ttf")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        None if k.get("caption") else done.append(a[10]) or _write(dst) and length)
    _many(ws, 1, caption=CAPTION, effects=["punch_in"])
    renderer.run(SETTINGS, {}, None, ws, index)
    assert done == [["punch_in"]]
    assert "rendered without: caption on s0\n" in capsys.readouterr().out


def test_output_held_open_for_a_moment_is_still_replaced(tmp_path, monkeypatch):
    """Windows: a virus scanner or the indexer keeps a fresh file open for a fraction of a second."""
    src, dst, tries = tmp_path / "new", tmp_path / "old", []
    _write(src), _write(dst, b"old")
    real = Path.replace

    def replace(self, target):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError("in use")
        return real(self, target)
    monkeypatch.setattr(renderer.time, "sleep", lambda s: None, raising=False)
    monkeypatch.setattr(Path, "replace", replace)
    assert renderer._move(src, dst) and dst.read_bytes() == b"new"


# loudness mastering
EBUR = """[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         {i} LUFS
    Threshold: -30.0 LUFS

  Loudness range:
    LRA:         {lra} LU
    Threshold: -40.0 LUFS
    LRA low:   -19.2 LUFS
    LRA high:  -13.2 LUFS

  True peak:
    Peak:       {peak} dBFS
"""


LOUDNORM = "loudnorm=I=-14:TP=-1.5:LRA=11"


@pytest.mark.parametrize("i, lra, peak, flt", [
    ("-20.0", "6.1", "-9.0", "volume=6.00dB"),  # room above the peaks: a plain gain
    ("-20.0", "6.1", "-3.0", f"{LOUDNORM}:measured_I=-20:offset=0.8,aresample=48000"),
    ("-20.0", "15.0", "-9.0", f"{LOUDNORM}:measured_I=-20:offset=0.8,aresample=48000"),
    ("-70.0", "0.0", "-inf", f"{LOUDNORM},aresample=48000")])  # silence
def test_master_uses_a_plain_gain_when_the_peaks_allow_it(monkeypatch, i, lra, peak, flt):
    cmds = []
    monkeypatch.setattr(renderer, "_measure_loudnorm", lambda *a: ":measured_I=-20:offset=0.8")
    monkeypatch.setattr(renderer.subprocess, "run", lambda cmd, **k: SimpleNamespace(
        stderr=EBUR.format(i=i, lra=lra, peak=peak)))
    monkeypatch.setattr(renderer, "_run", lambda args: cmds.append(args) or True)
    assert renderer._master("in.mov", -14.0, "out.mov")
    assert cmds[0][cmds[0].index("-af") + 1] == flt


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_chapter_with_loud_knocks_is_not_left_too_quiet(tmp_path):
    src, dst = tmp_path / "in.mov", tmp_path / "out.mov"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:r=10:d=30", "-f", "lavfi", "-i",
                    "anoisesrc=r=48000:c=pink:a=0.02:d=30:seed=3,volume='if(lt(mod(t,5),0.02),40,1)':eval=frame",
                    "-c:a", "pcm_s16le", str(src)], check=True)
    assert renderer._master(src, -14.0, dst)
    assert abs(renderer._loudness(["-i", dst]) + 14) < 1


def test_scenery_is_only_muted_when_music_takes_its_place(project, music, monkeypatch):
    ws, _, index = project
    muted = []
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, w, h, fps, rate, mute, *a, **k:
                        muted.append(mute) or _write(dst) and length)
    _plan(ws, 1, mute_original_audio=True, role="b_roll", end=4.0)
    renderer.run(SETTINGS, {}, None, ws, index)
    off = {**SETTINGS, "audio": {**SETTINGS.get("audio", {}), "broll_music_volume": 0}}
    renderer.run(off, {}, None, ws, index)  # music turned off: the same as having no song
    assert muted == [True, False]
    (ws / "audio_plan.json").unlink()  # no song: a silent video helps nobody
    renderer.run(SETTINGS, {}, None, ws, index)
    assert muted == [True, False]  # the same scene as with music off, from the cache


def test_scenery_too_short_for_music_is_not_silent(project, music, monkeypatch):
    ws, _, index = project
    muted = []
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, w, h, fps, rate, mute, *a, **k:
                        muted.append(mute) or _write(dst) and length)
    talk, view = {"clip_id": "a", "start": 0.0, "end": 5.0, "role": "a_roll"}, {
        "clip_id": "b", "start": 0.0, "end": 2.5, "role": "b_roll", "mute_original_audio": True}
    scenes = [talk, view, talk, view, {**view, "start": 5.0, "end": 7.5}, talk]
    (ws / "edit_plan.json").write_text(json.dumps({"chapters": [{"chapter_id": 1, "scenes": [
        {**s, "start": s["start"] + i, "end": s["end"] + i, "scene_id": f"s{i}"} for i, s in enumerate(scenes)]}]}), encoding="utf-8")
    renderer.run(SETTINGS, {}, None, ws, index)
    assert muted == [False, False, False, True, True, False]  # 2.5 s alone; 5 s together get the song


# filler-word counter (blocks/filler_counter.py)
@pytest.fixture
def counters(project, monkeypatch):
    calls = []
    monkeypatch.setattr(renderer, "_caption_font", lambda text: "font.ttf")
    monkeypatch.setattr(renderer, "_render_scene", lambda src, start, length, dst, *a, **k:
                        calls.append((dst.stem, k.get("counter"), k.get("note"))) or _write(dst) and length)
    return calls


def test_counter_off_renders_as_before_and_on_renders_only_talking_scenes_again(project, counters):
    ws, out, index = project
    index["clips"]["a"]["transcript_segments"] = [{"start": 0.0, "end": 2.0, "text": "şey ya"}]
    _many(ws)
    renderer.run(SETTINGS, {}, None, ws, index)
    assert counters == [("s0", None, None), ("s1", None, None), ("s2", None, None)]
    counters.clear()
    renderer.run({**SETTINGS, "filler_counter": {"enabled": True, "word": "şey"}}, {}, None, ws, index)
    got = {s: (c, n) for s, c, n in counters}
    assert got["s0"][0] == [(0.0, "şey: 1", "font.ttf")]
    assert any(n == ("Bu videoda 1 kez “şey” dedim", "font.ttf") for _, n in got.values())


def test_counter_badges_follow_each_other_without_overlap(monkeypatch):
    monkeypatch.setattr(renderer, "_badge_image", lambda *a: (5, 5))
    g = _graph(monkeypatch, 6.0, counter=[(1.0, "şey: 1", "f"), (2.0, "şey: 2", "f"), (5.5, "şey: 3", "f")],
               note=("özet", "f"))
    assert "enable='between(t,0.900,1.900)'" in g      # cut short by the next one
    assert "enable='between(t,1.900,3.700)'" in g      # full length
    assert "enable='between(t,5.400,6.000)'" in g      # what is left of the scene
    assert "enable='between(t,2.500,6.000)'" in g      # the summary: last seconds


def test_counter_badge_fits_the_frame(tmp_path):
    image = pytest.importorskip("PIL.Image")
    font = renderer._caption_font("şey: 12")
    if not font:
        pytest.skip("no font on this machine")
    for kind, text, (w, h) in (("count", "şey: 12", (640, 360)), ("note", "Bu videoda 160 kez “şey” dedim", (360, 640))):
        x, y = renderer._badge_image(text, font, kind, tmp_path / "b.png", w, h)
        bw, bh = image.open(tmp_path / "b.png").size
        assert x >= 0 and y >= 0 and x + bw <= w and y + bh <= h
