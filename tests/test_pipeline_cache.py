"""Analysis blocks: paid work (encode time, Whisper, Gemini tokens) is never thrown away
and never repeated without reason. The encode/probe calls are stubbed."""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import media_tagger, proxy_maker, transcriber  # noqa: E402
from test_new_project import _clip_id  # noqa: E402

TAGGED = {"duration": 12.0, "width": 3840, "height": 2160, "tags": ["#sunset"],
          "visual_summary": "sunset over the bay", "transcript": "merhaba", "has_speech": True}


@pytest.fixture
def project(tmp_path):
    ws, raw = tmp_path / "workspace", tmp_path / "raw"
    (ws / "proxies").mkdir(parents=True)
    raw.mkdir()
    src = (raw / "a.mp4").resolve()
    src.write_bytes(b"raw footage")
    return ws, raw, src, _clip_id(src)


def test_failed_encode_keeps_the_clips_analysis(project, monkeypatch):
    ws, raw, src, cid = project
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda *a, **k: False)  # e.g. SSD unplugged
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {cid: {**TAGGED, "path": str(src)}}})
    assert cid not in index["clips"]  # cannot be used in this draft...
    assert proxy_maker.load_clip_cache(ws)[cid]["tags"] == ["#sunset"]  # ...but nothing is lost


def test_replaced_source_file_is_analysed_again(project, monkeypatch):
    ws, raw, src, cid = project
    (ws / "proxies" / f"{cid}_360p30.mp4").write_bytes(b"proxy of the OLD file")
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {cid: {**TAGGED, "path": str(src)}}})
    assert index["clips"][cid]["tags"] == ["#sunset"]  # same file: cache hit

    src.write_bytes(b"a different, longer recording saved under the same name")
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda s, dst, *a, **k: dst.write_bytes(b"new") or True)
    monkeypatch.setattr(proxy_maker, "_probe", lambda p: (5.0, 1920, 1080))
    index = proxy_maker.run({}, {}, raw, ws, index)

    clip = index["clips"][cid]
    assert clip["duration"] == 5.0 and clip["tags"] == [] and "has_speech" not in clip
    assert (ws / "proxies" / f"{cid}_360p30.mp4").read_bytes() == b"new"


def test_clip_with_no_tags_is_not_sent_to_the_ai_twice(project, monkeypatch):
    ws, raw, src, cid = project
    proxy = ws / "proxies" / "p.mp4"
    proxy.write_bytes(b"proxy")
    calls = []

    class Provider:
        def analyze_clip(self, path, max_tags=8):
            calls.append(path)
            return {"tags": [], "visual_summary": "dark, inside a pocket", "flags": []}

    import providers
    monkeypatch.setattr(providers, "get_provider", lambda settings: Provider())
    index = {"clips": {cid: {"proxy_path": str(proxy), "tags": [], "flags": []}}}
    media_tagger.run({}, {}, raw, ws, index)
    media_tagger.run({}, {}, raw, ws, index)
    assert len(calls) == 1


def test_silent_clip_is_settled_without_loading_whisper(project, monkeypatch):
    ws, raw, src, cid = project
    monkeypatch.setattr(transcriber, "_has_audio", lambda path: False)  # e.g. drone footage
    monkeypatch.setattr(transcriber, "_engine", lambda cfg: pytest.fail("model must not load"))
    index = {"clips": {cid: {"path": str(src), "proxy_path": str(src), "flags": []}}}
    transcriber.run({}, {}, raw, ws, index)
    assert index["clips"][cid]["has_speech"] is False
    saved = json.loads((ws / "media_index.json").read_text(encoding="utf-8"))
    assert saved["clips"][cid]["has_speech"] is False
    assert not list(ws.glob("*.tmp"))


def test_gpu_failure_falls_back_to_cpu(capsys, monkeypatch):
    built = []

    class FakeModel:
        def __init__(self, name, device, compute_type):
            built.append(device)
            self.device = device

        def transcribe(self, src, **kw):
            if self.device == "cuda":
                raise RuntimeError("Library cublas64_12.dll is not found")
            seg = type("S", (), {"start": 0.0, "end": 1.0, "text": "merhaba", "no_speech_prob": 0.0})
            return [seg()], None

    monkeypatch.setattr("platform.system", lambda: "Windows")
    monkeypatch.setitem(sys.modules, "faster_whisper", type(sys)("faster_whisper"))
    sys.modules["faster_whisper"].WhisperModel = FakeModel
    monkeypatch.setitem(sys.modules, "ctranslate2", type(sys)("ctranslate2"))
    sys.modules["ctranslate2"].get_cuda_device_count = lambda: 1
    monkeypatch.setattr(transcriber, "_pcm", lambda src: src)
    have = []
    monkeypatch.setitem(sys.modules, "faster_whisper.utils", type(sys)("faster_whisper.utils"))
    sys.modules["faster_whisper.utils"].download_model = lambda name, local_files_only: have[0]
    _label, transcribe = transcriber._engine({"whisper_model": "small", "language": "tr"})
    assert "downloading the speech model" in capsys.readouterr().out  # minutes without a word otherwise
    have.append("cached")
    built.clear()
    _label, transcribe = transcriber._engine({"whisper_model": "small", "language": "tr"})
    assert "downloading" not in capsys.readouterr().out
    assert transcribe("a.mp4")["segments"][0]["text"] == "merhaba"
    assert transcribe("b.mp4")["segments"] and built == ["cuda", "cpu"]  # switched once, stays


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_sound_is_decoded_by_ffmpeg_not_by_pyav(tmp_path):
    src = tmp_path / "a.mp4"  # (faster-whisper 1.2 cannot open files with PyAV 19)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:r=44100:d=2", "-ac", "2",
                    str(src)], check=True)
    pcm = transcriber._pcm(src)
    assert pcm.dtype == "float32" and abs(len(pcm) - 32000) < 1600 and 0.05 < abs(pcm).max() <= 1


def _two_clips(project, monkeypatch, transcribe):
    ws, *_ = project
    monkeypatch.setattr(transcriber, "_has_audio", lambda p: True)
    monkeypatch.setattr(transcriber, "_engine", lambda cfg: ("fake", transcribe))
    return ws, {"clips": {c: {"path": f"{c}.mp4", "flags": []} for c in "ab"}}


def test_run_stops_when_no_clip_could_be_transcribed(project, monkeypatch):
    def broken(src):
        raise RuntimeError("engine is broken")
    ws, index = _two_clips(project, monkeypatch, broken)
    with pytest.raises(RuntimeError, match="failed on every clip.*engine is broken"):
        transcriber.run({}, {}, None, ws, index)  # not a whole video without its speech


def test_clips_that_could_not_be_transcribed_are_reported(project, monkeypatch, capsys):
    def half(src):
        if src == "b.mp4":
            raise RuntimeError("bad sound")
        return {"segments": []}
    ws, index = _two_clips(project, monkeypatch, half)
    transcriber.run({}, {}, None, ws, index)
    assert "[transcriber] NOTICE: no speech text for 1 file(s): b.mp4" in capsys.readouterr().out
    assert "has_speech" not in index["clips"]["b"]  # tried again by the next run


@pytest.mark.parametrize("found", [[], [{"start": 0, "end": 1, "text": "merhaba"}]])  # nobody talks / talks
def test_one_clip_that_never_works_does_not_stop_the_next_run(project, monkeypatch, capsys, found):
    def one(src):
        if src == "b.mp4":
            raise RuntimeError("bad sound")
        return {"segments": found}
    ws, index = _two_clips(project, monkeypatch, one)
    transcriber.run({}, {}, None, ws, index)
    transcriber.run({}, {}, None, ws, index)  # only b is left to do
    assert capsys.readouterr().out.count("no speech text for 1 file(s): b.mp4") == 2


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_half_copied_file_gives_only_what_can_be_read(tmp_path, capsys):
    ws, raw = tmp_path / "workspace", tmp_path / "raw"
    ws.mkdir(), raw.mkdir()
    src = raw / "a.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=12",
                    "-movflags", "+faststart", str(src)], check=True)
    data = src.read_bytes()
    src.write_bytes(data[:len(data) // 2])
    clip, = proxy_maker.run({}, {}, raw, ws, {"clips": {}})["clips"].values()
    assert 2 < clip["duration"] < 10
    assert "NOTICE: only the first part of 1 file(s) is readable: a.mp4\n" in capsys.readouterr().out


def test_silent_clips_do_not_prove_that_the_engine_works(project, monkeypatch):
    def broken(src):
        raise RuntimeError("engine is broken")
    ws, index = _two_clips(project, monkeypatch, broken)
    monkeypatch.setattr(transcriber, "_has_audio", lambda p: p != "a.mp4")
    with pytest.raises(RuntimeError, match="failed on every clip"):
        transcriber.run({}, {}, None, ws, index)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_file_without_a_written_length_is_used(tmp_path, capsys):
    ws, raw = tmp_path / "workspace", tmp_path / "raw"
    ws.mkdir(), raw.mkdir()
    with open(raw / "live.mkv", "wb") as f:  # a live recording: the length is never filled in
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=4",
                        "-f", "matroska", "-"], stdout=f, check=True)
    clip, = proxy_maker.run({}, {}, raw, ws, {"clips": {}})["clips"].values()
    assert 3.8 < clip["duration"] < 4.2
    assert "NOTICE" not in capsys.readouterr().out


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_an_interrupted_encode_stops_ffmpeg(monkeypatch):
    def closed(*a, **k):
        raise BrokenPipeError
    monkeypatch.setattr(proxy_maker, "print", closed, raising=False)
    monkeypatch.setattr(proxy_maker, "PROGRESS_EVERY_S", 0)
    cmd = ["ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc2=s=64x64:r=30:d=20", "-f", "null", "-"]
    at = time.monotonic()
    with pytest.raises(BrokenPipeError):
        proxy_maker._encode(cmd, 20, "(1/1)", "a.mp4")
    assert time.monotonic() - at < 10


def test_relative_music_folder_is_resolved_from_the_project_root():
    from blocks import beat_detector
    assert beat_detector._music_folder({"audio": {"music_folder": "music"}}) == beat_detector.ROOT / "music"


def test_touched_file_with_the_same_content_keeps_its_analysis(project):
    import os
    ws, raw, src, cid = project
    (ws / "proxies" / f"{cid}_360p30.mp4").write_bytes(b"proxy")
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {cid: {**TAGGED, "path": str(src)}}})
    st = src.stat()
    os.utime(src, (st.st_atime, st.st_mtime + 3600))  # FAT drive after a DST change, a copy tool
    index = proxy_maker.run({}, {}, raw, ws, index)
    assert index["clips"][cid]["tags"] == ["#sunset"]  # paid tags are not thrown away


def test_unreadable_source_is_skipped_not_fatal(project, monkeypatch):
    ws, raw, src, cid = project
    (ws / "proxies" / f"{cid}_360p30.mp4").write_bytes(b"proxy")
    assert proxy_maker._sig(raw / "gone.mp4") is None  # broken link, file removed mid-run
    monkeypatch.setattr(proxy_maker, "_sig", lambda p: None)
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {cid: {**TAGGED, "path": str(src)}}})
    assert cid not in index["clips"]
    assert proxy_maker.load_clip_cache(ws)[cid]["tags"] == ["#sunset"]


def test_older_signature_format_does_not_force_a_new_analysis(project):
    ws, raw, src, cid = project
    (ws / "proxies" / f"{cid}_360p30.mp4").write_bytes(b"proxy")
    old = {**TAGGED, "path": str(src), "sig": [src.stat().st_size, 1234567890]}
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {cid: old}})
    assert index["clips"][cid]["tags"] == ["#sunset"]


def test_beats_of_an_unchanged_song_are_not_computed_again(tmp_path, monkeypatch):
    from blocks import beat_detector
    song, calls = tmp_path / "song.mp3", []
    song.write_bytes(b"mp3")
    monkeypatch.setattr(beat_detector, "_features", lambda t: {"bpm": 100.0, "energy": 0.5})
    monkeypatch.setattr(beat_detector, "_detect", lambda t: calls.append(t) or (100.0, [0.6, 1.2], 30.0, True))
    for _ in range(2):
        feats = beat_detector._analyze_all([song], tmp_path)
        assert feats[song]["bpm"] == 100.0
        assert beat_detector._beats(song, tmp_path) == (100.0, [0.6, 1.2], 30.0)
    assert len(calls) == 1
    song.write_bytes(b"another song")
    beat_detector._beats(song, tmp_path)
    assert len(calls) == 2


def test_the_constant_grid_fallback_is_not_remembered(tmp_path, monkeypatch):
    from blocks import beat_detector
    song, calls = tmp_path / "song.mp3", []
    song.write_bytes(b"mp3")
    monkeypatch.setattr(beat_detector, "_detect", lambda t: calls.append(t) or (120.0, [0.5], 30.0, False))
    beat_detector._beats(song, tmp_path)
    beat_detector._beats(song, tmp_path)
    assert len(calls) == 2


def test_files_that_cannot_be_read_are_said_on_screen(project, monkeypatch, capsys):
    import ui_server
    ws, raw, src, _ = project
    (raw / "b.mov").write_bytes(b"cut short")
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda s, dst, *a, **k:
                        s.name == "a.mp4" and bool(dst.write_bytes(b"proxy")))
    monkeypatch.setattr(proxy_maker, "_probe", lambda p: (5.0, 1920, 1080))
    proxy_maker.run({}, {}, raw, ws, {"clips": {}})
    run = ui_server.RunState()
    for line in capsys.readouterr().out.splitlines():
        run.append(line)
    assert run.info()["notice"] == "could not read 1 file(s): b.mov"
    run.append("[renderer] WARNING: rendered without: music in chapter 2")  # both are said
    assert run.info()["notice"] == ("could not read 1 file(s): b.mov · "
                                    "WARNING: rendered without: music in chapter 2")


def test_other_video_formats_are_named_not_passed_over_in_silence(project, monkeypatch, capsys):
    ws, raw, src, cid = project
    for name in ("b.MTS", "c.mkv", "d.m4v", "notes.txt", ".hidden.mts"):
        (raw / name).write_bytes(b"x")
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda s, dst, *a, **k: dst.write_bytes(b"p") or True)
    monkeypatch.setattr(proxy_maker, "_probe", lambda s: (5.0, 640, 360))
    index = proxy_maker.run({}, {}, raw, ws, {"clips": {}})
    assert sorted(Path(c["path"]).name for c in index["clips"].values()) == ["a.mp4", "c.mkv", "d.m4v"]
    assert "NOTICE: 1 video(s) in an unsupported format: b.MTS\n" in capsys.readouterr().out


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_big_file_says_how_far_it_is(tmp_path, monkeypatch, capsys):
    src, dst = tmp_path / "big.mp4", tmp_path / "proxy.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=30:d=40",
                    "-c:v", "libx264", "-preset", "ultrafast", str(src)], check=True)
    monkeypatch.setattr(proxy_maker, "PROGRESS_EVERY_S", 0)
    assert proxy_maker._make_proxy(src, dst, 360, 30, "(2/5)") and dst.stat().st_size
    said = [int(n) for n in re.findall(r"^\[proxy_maker\] \(2/5\) (\d+)% big\.mp4$",
                                       capsys.readouterr().out, re.M)]
    assert said and said == sorted(set(said)) and said[-1] <= 99
    (tmp_path / "bad.mp4").write_bytes(b"no video")
    assert not proxy_maker._make_proxy(tmp_path / "bad.mp4", dst.with_name("b.mp4"), 360)


def test_a_draft_without_music_says_so(tmp_path, capsys):
    import ui_server
    from blocks import beat_detector
    (tmp_path / "empty").mkdir()
    beat_detector.run({"audio": {"music_source": "local", "music_folder": str(tmp_path / "empty")}}, {}, None, tmp_path,
                      {"clips": {}})
    line = next(x for x in capsys.readouterr().out.splitlines() if "NOTICE" in x)
    run = ui_server.RunState()
    run.status = "done"
    run.append(line)
    assert "no music was found" in run.info()["notice"]


def test_unplayable_songs_are_left_out_and_licences_are_said(tmp_path, monkeypatch, capsys):
    from blocks import beat_detector
    page, good = tmp_path / "jamendo_1.mp3", tmp_path / "jamendo_2.mp3"
    for f in (page, good):
        f.write_bytes(b"x")
    attribution = {"credit": "Music: B", "commercial_safe": False}
    settings = {"audio": {"music_source": "api", "music_folder": str(tmp_path / "none")}}
    monkeypatch.setattr(beat_detector, "_jamendo_pick", lambda *a: [(page, attribution), (good, attribution)])
    monkeypatch.setattr(beat_detector, "_analyze_all", lambda tracks, ws: {good: {"bpm": 100.0, "energy": 0.5}})
    monkeypatch.setattr(beat_detector, "_detect", lambda t: (100.0, [0.6], 30.0, True))
    monkeypatch.setattr(beat_detector, "_ffprobe_duration", lambda t: 0.0)
    beat_detector.run(settings, {}, None, tmp_path, {"clips": {}})
    tracks = json.loads((tmp_path / "audio_plan.json").read_text(encoding="utf-8"))["tracks"]
    assert [t["track"] for t in tracks] == [str(good)]
    assert not page.exists()      # an error page saved as a song: downloaded again next time
    assert "NOTICE: 1 song(s) have no license that clearly allows a video that earns money: jamendo_2.mp3\n" in capsys.readouterr().out
    monkeypatch.setattr(beat_detector, "_analyze_all", lambda tracks, ws: {})
    beat_detector.run(settings, {}, None, tmp_path, {"clips": {}})
    assert "NOTICE: no music was found" in capsys.readouterr().out and not (tmp_path / "audio_plan.json").exists()


@pytest.mark.parametrize("platform,hardware", [("darwin", [True, False, False]), ("linux", [False, False]), ("win32", [False])])
def test_only_a_mac_reads_video_with_its_chip_and_falls_back(monkeypatch, tmp_path, platform, hardware):
    cmds = []
    monkeypatch.setattr(proxy_maker, "_encode", lambda cmd, *a: cmds.append(cmd) and False)
    monkeypatch.setattr(proxy_maker, "_h264_encoder", lambda: "libx264" if platform == "win32" else "h264_videotoolbox")
    monkeypatch.setattr(proxy_maker, "_cfr_args", lambda: [])
    monkeypatch.setattr(proxy_maker, "_probe", lambda src: None)
    monkeypatch.setattr(proxy_maker.color, "sdr_filter", lambda src: "")
    monkeypatch.setattr(proxy_maker.sys, "platform", platform)
    assert not proxy_maker._make_proxy(tmp_path / "a.mp4", tmp_path / "p.mp4", 360)
    assert ["-hwaccel" in c for c in cmds] == hardware and "libx264" in cmds[-1]


def test_only_songs_without_licence_strings_count_as_safe(monkeypatch):
    import types
    import requests
    from blocks import beat_detector
    cc = "http://creativecommons.org/licenses/"
    licences = {"ok": cc + "by/3.0/", "alike": cc + "by-sa/3.0/", "nc": cc + "by-nc/3.0/", "unknown": ""}
    songs = [{"name": n, "license_ccurl": u, "audiodownload_allowed": True, "audiodownload": "x"} for n, u in licences.items()]
    answer = types.SimpleNamespace(raise_for_status=lambda: None,
                                   json=lambda: {"headers": {"status": "success"}, "results": songs})
    monkeypatch.setattr(requests, "get", lambda *a, **k: answer)
    assert [t["name"] for t in beat_detector._jamendo_search("id", "chill", strict=True)] == ["ok"]
    assert len(beat_detector._jamendo_search("id", "chill", strict=False)) == 4


TALK = {"pipeline": ["proxy_maker", "transcriber", "ai_director"]}


def _shared(project, monkeypatch, tmp_path):
    ws, raw, src, cid = project
    shared = tmp_path / "ortak"
    shared.mkdir()
    (shared / "zenbeach.mp4").write_bytes(b"view")
    (shared / "a.mp4").symlink_to(src)  # the folder's own file, reached from the shared folder too
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda s, dst, *a, **k: dst.write_bytes(b"p") or True)
    monkeypatch.setattr(proxy_maker, "_probe", lambda s: (5.0, 640, 360))
    return ws, raw, shared, {"general": {"shared_broll_folder": f'  {shared}  '}}


def test_shared_broll_folder_adds_its_videos_as_pictures_only(project, monkeypatch, tmp_path, capsys):
    ws, raw, shared, settings = _shared(project, monkeypatch, tmp_path)
    index = proxy_maker.run(settings, TALK, raw, ws, {"clips": {}})
    got = {Path(c["path"]).name: c.get("shared", False) for c in index["clips"].values()}
    assert got == {"a.mp4": False, "zenbeach.mp4": True}  # a file in both belongs to the folder
    assert "shared B-roll folder: 1 video(s), used as B-roll only (ortak)" in capsys.readouterr().out
    # the same clip as the folder's own video in a later draft: a talk again, its analysis kept
    index = proxy_maker.run({}, TALK, shared, ws, index)
    assert all("shared" not in c for c in index["clips"].values())


@pytest.mark.parametrize("settings, mode", [
    ({"general": {"shared_broll_folder": ""}}, TALK),
    (None, {"pipeline": ["proxy_maker", "media_tagger", "montage_planner"]}),  # a music video: its own folder
])
def test_shared_broll_folder_unused(project, monkeypatch, tmp_path, settings, mode):
    ws, raw, shared, on = _shared(project, monkeypatch, tmp_path)
    index = proxy_maker.run(settings or on, mode, raw, ws, {"clips": {}})
    assert [Path(c["path"]).name for c in index["clips"].values()] == ["a.mp4"]


def test_missing_shared_broll_folder_is_said_and_skipped(project, monkeypatch, tmp_path, capsys):
    ws, raw, shared, _ = _shared(project, monkeypatch, tmp_path)
    index = proxy_maker.run({"general": {"shared_broll_folder": str(tmp_path / "yok")}}, TALK, raw, ws, {"clips": {}})
    assert len(index["clips"]) == 1 and "shared B-roll folder not found" in capsys.readouterr().out
    assert proxy_maker.shared_folder({"general": {"shared_broll_folder": str(raw)}}, TALK, raw) is None


def test_useall_in_a_shortcut_name_marks_the_same_clip_without_new_analysis(project, monkeypatch, tmp_path):
    ws, raw, shared, _ = _shared(project, monkeypatch, tmp_path)
    index = proxy_maker.run({}, TALK, shared, ws, {"clips": {}})
    cid = next(k for k, c in index["clips"].items() if Path(c["path"]).name == "zenbeach.mp4")
    folder = tmp_path / "konu"
    folder.mkdir()
    (folder / "sahil yuruyusu useall.mp4").symlink_to(shared / "zenbeach.mp4")
    index = proxy_maker.run({}, TALK, folder, ws, index)
    assert list(index["clips"]) == [cid] and index["clips"][cid]["use_all"] is True  # same id: nothing redone
    index = proxy_maker.run({}, TALK, shared, ws, index)   # its plain name elsewhere: an ordinary clip again
    assert "use_all" not in index["clips"][cid]
