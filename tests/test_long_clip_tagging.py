"""A long clip is tagged from still frames, a short one as a video."""
import types as pytypes

from blocks import media_tagger as mt


class Provider:
    def __init__(self):
        self.asked = []

    def analyze_clip(self, path, max_tags=8):
        self.asked.append("video")
        return {"tags": ["a"], "visual_summary": "s", "flags": []}

    def analyze_frames(self, frames, max_tags=8):
        self.asked.append(len(frames))
        return {"tags": ["a"], "visual_summary": "s", "flags": []}


def _ffmpeg(monkeypatch, out, code=0):
    seen = []
    monkeypatch.setattr(mt.subprocess, "run", lambda cmd, **k: seen.append(float(cmd[4])) or
                        pytypes.SimpleNamespace(returncode=code, stdout=out))
    return seen


def test_only_long_clips_are_sent_as_frames(monkeypatch):
    seen, p = _ffmpeg(monkeypatch, b"jpg"), Provider()
    mt._analyze(p, {"proxy_path": "p.mp4", "duration": 120}, 8)
    mt._analyze(p, {"proxy_path": "p.mp4", "duration": 600}, 8)
    mt._analyze(p, {"proxy_path": "p.mp4", "duration": 7200}, 8)
    assert p.asked == ["video", 30, mt.MAX_FRAMES]
    assert seen[0] < 20 and 580 < seen[29] < 600  # from the beginning to the end


def test_unreadable_frames_fall_back_to_the_video(monkeypatch):
    _ffmpeg(monkeypatch, b"", 1)
    p = Provider()
    mt._analyze(p, {"proxy_path": "p.mp4", "duration": 600}, 8)
    assert p.asked == ["video"]
