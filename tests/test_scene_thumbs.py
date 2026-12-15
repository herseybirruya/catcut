"""Scene card thumbnails: one cached frame per scene, taken from the proxy."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ui_server  # noqa: E402

client = TestClient(ui_server.app)


@pytest.fixture
def clip(tmp_path, monkeypatch):
    src = tmp_path / "abc_360p30.mp4"
    src.write_bytes(b"video")
    monkeypatch.setattr(ui_server, "WORKSPACE", tmp_path / "workspace")
    monkeypatch.setattr(ui_server, "_resolve_clip_file", lambda cid: src)
    calls = []

    def grab(path, t, dst, look=""):
        calls.append(t)
        Path(dst).write_bytes(b"jpg")
        return True
    monkeypatch.setattr(ui_server, "_grab_frame", grab)
    return calls


def test_frame_is_made_once_then_served_from_disk(clip):
    for _ in range(2):
        r = client.get("/api/frame/abc?t=3.21")
        assert r.status_code == 200 and r.content == b"jpg"
        assert r.headers["content-type"] == "image/jpeg"
    assert clip == [3.2]


def test_frames_live_with_the_proxies_so_disk_cleanup_removes_them(clip):
    client.get("/api/frame/abc?t=1")
    assert list((ui_server.WORKSPACE / "proxies" / "frames").glob("abc_*.jpg"))


def test_failed_grab_is_a_404_and_leaves_no_file(clip, monkeypatch):
    monkeypatch.setattr(ui_server, "_grab_frame", lambda *a: False)
    assert client.get("/api/frame/abc?t=1").status_code == 404
    assert not list((ui_server.WORKSPACE / "proxies" / "frames").iterdir())


@pytest.mark.parametrize("t", ["nan", "inf", "-4", "x"])
def test_bad_time_is_refused(clip, t):
    assert client.get(f"/api/frame/abc?t={t}").status_code in (400, 422)
    assert clip == []


def test_proxy_cleanup_removes_the_frames(clip):
    from blocks import proxy_maker
    client.get("/api/frame/abc?t=1")
    proxy_maker.cleanup(ui_server.WORKSPACE)
    assert not list((ui_server.WORKSPACE / "proxies").rglob("*.jpg"))


def test_a_frame_can_be_shown_with_a_colour_look(clip, monkeypatch):
    from blocks.renderer import LOOKS
    used = []
    monkeypatch.setattr(ui_server, "_grab_frame", lambda p, t, dst, look="": used.append(look) or bool(Path(dst).write_bytes(b"jpg")))
    for look in ("none", "vivid_travel"):
        for _ in range(2):  # each look has its own cached file
            assert client.get(f"/api/frame/abc?t=1&look={look}").status_code == 200
    assert used == ["", LOOKS["vivid_travel"]["filter"]]
    assert client.get("/api/frame/abc?t=1&look=../x").status_code == 400
