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
    monkeypatch.setattr(proxy_maker, "_probe", lambda src: None)
    monkeypatch.setattr(proxy_maker, "_encode", lambda cmd, *a: cmds.append(cmd) or
                        bool(Path(cmd[-1]).write_bytes(b"p")))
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


# HDR (iPhone HLG, PQ cameras)
HLG = {"color_space": "bt2020nc", "color_transfer": "arib-std-b67", "color_range": "tv"}
PQ = {**HLG, "color_transfer": "smpte2084"}


@pytest.fixture
def luts(tmp_path, monkeypatch):
    monkeypatch.setattr(color, "LUT_DIR", tmp_path / "it's [a] test,; lüt")
    return color.LUT_DIR


def test_hdr_goes_through_a_table_that_is_written_once(tagged, luts):
    for name, fields in (("hlg", HLG), ("pq", PQ)):
        flt = color.sdr_filter(tagged(name + ".mov", **fields))
        table = next(luts.glob(f"{name}*.cube"))
        assert flt.index("in_color_matrix=bt2020") < flt.index("lut3d=") < flt.index("out_color_matrix=bt709")
        assert flt.endswith("format=yuv420p")
        table.write_text("kept", encoding="utf-8")
        color.sdr_filter(tagged(name + "2.mov", **fields))
        assert table.read_text(encoding="utf-8") == "kept"
    assert len(list(luts.iterdir())) == 2  # no temp file left


def test_hdr_without_a_table_still_renders(tagged, luts, monkeypatch, capsys):
    luts.parent.mkdir(exist_ok=True)
    luts.write_text("a file where the folder should be", encoding="utf-8")
    flt = color.sdr_filter(tagged(**HLG))
    assert "lut3d" not in flt and "in_color_matrix=bt2020" in flt
    assert "WARNING" in capsys.readouterr().out


def test_path_in_a_filter_is_escaped_for_both_parsers():
    assert color.filter_path("C:/a'b/x,y[1].cube") == r"C\\:/a\\\'b/x\,y\[1\].cube"


@pytest.mark.parametrize("kind, signal", [("hlg", lambda n: _hlg(n)), ("pq", lambda n: _pq(n))])
def test_hdr_tones(kind, signal):
    """Dark to mid tones keep the exact SDR value, highlights roll off softly, greys stay grey."""
    np = pytest.importorskip("numpy")
    nits = [0, 1, 10, 26, 50, 80, 203, 400, 700, 1000]
    out = color.to_sdr(np.array([[signal(n)] * 3 for n in nits]), kind) * 255
    assert np.abs(out - out[:, :1]).max() < 0.5
    grey = out[:, 0]
    for n, got in list(zip(nits, grey))[:6]:
        assert abs(got - 255 * (n / 203) ** (1 / 2.4)) < 0.6
    assert 222 < grey[6] < 240 and grey[6] < grey[7] < grey[8] <= grey[9] and grey[9] > 254


def _pq(n):  # BT.2100 PQ inverse EOTF
    y = (n / 10000) ** 0.1593017578125
    return ((0.8359375 + 18.8515625 * y) / (1 + 18.6875 * y)) ** 78.84375


def _hlg(n):  # BT.2100 HLG inverse OOTF (1000 nits, gamma 1.2) + OETF, for a grey
    import math
    e = (n / 1000) ** (1 / 1.2)
    return math.sqrt(3 * e) if e <= 1 / 12 else 0.17883277 * math.log(12 * e - 0.28466892) + 0.55991073


def test_only_hdr_proxies_are_made_again(tagged, luts, tmp_path, monkeypatch):
    """A proxy from before the HDR conversion is replaced; all the others stay."""
    made, folder, ws = [], tmp_path / "in", tmp_path / "workspace"
    monkeypatch.setattr(proxy_maker, "_make_proxy", lambda s, dst, *a, **k:
                        made.append(s.name) or dst.write_bytes(b"new") or True)
    monkeypatch.setattr(proxy_maker, "_probe", lambda p: (5.0, 1920, 1080))
    monkeypatch.setattr(proxy_maker, "_h264_encoder", lambda: "libx264")
    folder.mkdir()
    for name, fields in (("sdr.mov", {}), ("hdr.mov", HLG)):
        tagged(name, **fields).replace(folder / name)
    index = {"clips": {}}
    for src in folder.iterdir():  # both were analysed by the previous version
        cid = proxy_maker.hashlib.sha1(str(src.resolve()).encode()).hexdigest()[:10]
        proxy = ws / "proxies" / f"{cid}_360p30.mp4"
        proxy.parent.mkdir(parents=True, exist_ok=True)
        proxy.write_bytes(b"old")
        index["clips"][cid] = {"path": str(src), "proxy_path": str(proxy), "tags": ["#paid"],
                               "duration": 5.0, "sig": 1}
    for _ in range(2):
        proxy_maker.run({}, {}, folder, ws, index)
        assert made == ["hdr.mov"]
    assert all(c["tags"] == ["#paid"] and Path(c["proxy_path"]).is_file() for c in index["clips"].values())
    assert len(list((ws / "proxies").iterdir())) == 2


def test_brightness_is_measured_on_the_converted_picture(tagged, luts, monkeypatch):
    cmds = []
    monkeypatch.setattr(renderer.subprocess, "run", lambda cmd, **k: cmds.append(cmd) or
                        type("R", (), {"stdout": "lavfi.signalstats.YAVG=120"}))
    assert renderer._measure_luma(tagged(**HLG)) == 120
    vf = cmds[-1][cmds[-1].index("-vf") + 1]
    assert vf.index("lut3d") < vf.index("format=yuv420p") < vf.index("signalstats")


def test_cache_keys_contain_the_conversion(tagged, luts, monkeypatch):
    """A part made with the pale fallback, or with an older table, is not reused later."""
    sdr, hdr = tagged("a.mov"), tagged("b.mov", **HLG)
    def fail(kind):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(color, "_lut", fail)
        before = renderer._file_sig(sdr), renderer._file_sig(hdr)
    after = renderer._file_sig(sdr), renderer._file_sig(hdr)
    assert before[0] == after[0] and before[1] != after[1]
    monkeypatch.setattr(color, "LUT_VERSION", 99)
    assert renderer._file_sig(sdr) == after[0] and renderer._file_sig(hdr) != after[1]
