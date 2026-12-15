"""color: which sources are converted to SDR BT.709 and which are left alone. No FFmpeg needed:
the ffprobe answer is stubbed."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from blocks import color, proxy_maker, renderer  # noqa: E402


@pytest.fixture
def tagged(tmp_path, monkeypatch):
    """Make a file whose ffprobe colour fields are the given ones."""
    tags = {}
    monkeypatch.setattr(color, "_probe", lambda path: tags[Path(path).name])

    def make(name="a.mov", **fields):
        (tmp_path / name).write_bytes(b"x")
        tags[name] = fields
        return tmp_path / name
    return make


@pytest.mark.parametrize("fields", [
    {}, {"color_space": "unknown"}, {"color_space": "bt709", "color_range": "tv"}])
def test_bt709_and_untagged_pixels_are_not_touched(tagged, fields):
    assert color.sdr_filter(tagged(**fields)) == ""


@pytest.mark.parametrize("fields, matrix", [
    ({"color_space": "smpte170m"}, "smpte170m"), ({"color_space": "bt470bg"}, "bt470bg"),
    ({"color_space": "bt709", "color_range": "pc"}, "bt709"), ({"color_range": "pc"}, "bt709"),
    ({"color_space": "bt2020nc", "color_transfer": "bt709"}, "bt2020")])
def test_other_matrices_and_full_range_are_really_converted(tagged, fields, matrix):
    flt = color.sdr_filter(tagged(**fields))
    assert f"in_color_matrix={matrix}:out_color_matrix=bt709:out_range=tv" in flt
    assert flt.endswith("format=yuv420p")


def test_unreadable_file_is_left_to_the_encoder(tmp_path):
    assert color.sdr_filter(tmp_path / "gone.mov") == ""


def test_every_picture_of_a_scene_gets_the_same_label(tagged, monkeypatch):
    cmds = []
    monkeypatch.setattr(renderer, "_run", lambda cmd: cmds.append([str(c) for c in cmd]) or True)
    monkeypatch.setattr(renderer, "_has_audio", lambda p: True)
    monkeypatch.setattr(renderer, "_cfr_args", lambda: [])
    monkeypatch.setattr(renderer, "_ENCODER", "libx264")
    old, new = tagged("old.mov", color_space="smpte170m"), tagged("new.mov")
    renderer._render_scene(new, 0.0, 4.0, Path("s.mov"), 640, 360, 30, "8M",
                           overlays=[(old, 0.0, 1.0, 1.0, "eq=gamma=2")], stickers=[("i.png", 1.0, 1.0)])
    graph = cmds[0][cmds[0].index("-filter_complex") + 1].split(";")
    assert "in_color_matrix" not in graph[0] and color.TAG in graph[0]
    assert graph[1].index("in_color_matrix=smpte170m") < graph[1].index("eq=gamma=2") < graph[1].index(color.TAG)
    assert "out_color_matrix=bt709" in next(f for f in graph if f.endswith("[s2]"))  # RGB picture
    for encoder in ("libx264", "h264_videotoolbox"):
        monkeypatch.setattr(renderer, "_ENCODER", encoder)
        assert " ".join(color.TAG_ARGS) in " ".join(map(str, renderer._vcodec("8M", True)))


def test_proxy_is_converted_and_labelled_like_the_render(tagged, tmp_path, monkeypatch):
    cmds = []
    monkeypatch.setattr(proxy_maker, "_h264_encoder", lambda: "libx264")
    monkeypatch.setattr(proxy_maker, "_cfr_args", lambda: [])
    monkeypatch.setattr(proxy_maker.subprocess, "run", lambda cmd, **k: cmds.append(cmd) or
                        Path(cmd[-1]).write_bytes(b"p") and type("R", (), {"returncode": 0}))
    for src, converted in ((tagged("a.mov"), False), (tagged("b.mov", color_space="bt470bg"), True)):
        assert proxy_maker._make_proxy(src, tmp_path / "p.mp4", 360)
        vf = cmds[-1][cmds[-1].index("-vf") + 1]
        assert ("in_color_matrix=bt470bg" in vf) is converted and vf.endswith(color.TAG)
        assert " ".join(color.TAG_ARGS) in " ".join(cmds[-1])


def test_rgb_sources_are_converted_with_the_video_matrix(tagged):
    for pix in ("bgra", "gbrp", "pal8", "rgb24"):
        assert "out_color_matrix=bt709" in color.sdr_filter(tagged(pix_fmt=pix))


def test_jpegs_are_written_in_the_matrix_every_viewer_expects(tagged, tmp_path, monkeypatch):
    import ui_server
    from blocks import meme_library, publish_kit
    cmds = []
    for mod in (ui_server, publish_kit, meme_library):
        monkeypatch.setattr(mod.subprocess, "run", lambda cmd, **k: cmds.append(list(map(str, cmd))) or
                            type("R", (), {"returncode": 1, "stdout": b""}))
    src = tagged(color_space="bt2020nc")
    ui_server._grab_frame(src, 1.0, tmp_path / "a.jpg", "hue=s=0")
    publish_kit._export_frame(src, 1.0, tmp_path / "b.jpg")
    meme_library._frame_jpeg(src, 2.0, tmp_path)
    assert len(cmds) >= 3
    for cmd in cmds:
        vf = cmd[cmd.index("-vf") + 1]
        assert "in_color_matrix=bt2020" in vf and vf.endswith(color.JPEG)
    assert cmds[0][cmds[0].index("-vf") + 1].index("bt2020") < cmds[0][cmds[0].index("-vf") + 1].index("hue")
