"""color: every picture that goes into a video becomes the same thing: 8-bit SDR BT.709.

Phones and cameras mix formats: BT.601 (phone JPEGs, older cameras), full range, HDR.
`sdr_filter(path)` returns the FFmpeg filter that really converts such a file, or "" when its
pixels are right already; a file without colour tags counts as BT.709 and is left alone.

HDR (iPhone HLG, PQ cameras) goes through a 3D table (.cube) that is computed here once and applied
with `lut3d`, because zscale / libplacebo are missing from many FFmpeg builds. The steps:
  signal -> light of a 1000 nit screen  BT.2100 (PQ EOTF; HLG inverse OETF + OOTF, gamma 1.2)
  BT.2020 -> BT.709 colours             BT.2087; a colour outside BT.709 loses saturation
  203 nits = SDR white                  BT.2408 level; BT.2390 roll-off on the largest channel,
                                        exact up to ~85 nits (skin, mid tones), soft above
  light -> signal                       BT.1886 (gamma 2.4)
"""
import functools
import json
import os
import re
import subprocess
from pathlib import Path

LUT_DIR = Path(__file__).resolve().parent.parent / "workspace" / "luts"
# Bump LUT_VERSION with every change of to_sdr, together with renderer.CACHE_VERSION.
LUT_VERSION, LUT_SIZE = 1, 49
HDR = {"arib-std-b67": "hlg", "smpte2084": "pq"}  # ffprobe color_transfer
PEAK, WHITE = 1000.0, 203.0  # nits
# ffprobe color_space -> name of the `scale` filter
MATRIX = {"bt470bg": "bt470bg", "smpte170m": "smpte170m", "fcc": "fcc", "smpte240m": "smpte240m",
          "bt2020nc": "bt2020", "bt2020c": "bt2020"}
TO_709 = ("out_color_matrix=bt709:out_range=tv:"
          "flags=bicubic+accurate_rnd+full_chroma_int+full_chroma_inp")
# End of a frame grab: JPEG viewers expect full-range BT.601, FFmpeg does not convert by itself.
JPEG = ("scale=in_color_matrix=bt709:out_color_matrix=bt601:out_range=pc:"
        "flags=bicubic+accurate_rnd+full_chroma_int+full_chroma_inp,format=yuvj420p")
# The one label of every encoded picture: as a filter, and for encoders that ignore frame labels.
TAG = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
TAG_ARGS = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
            "-color_trc", "bt709"]


def _probe(path):
    """Colour fields of the first video stream, {} when the file cannot be read."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=pix_fmt,color_range,color_space,color_transfer", "-of", "json",
                              str(path)], capture_output=True, encoding="utf-8", errors="replace")
        return json.loads(out.stdout)["streams"][0]
    except (OSError, ValueError, KeyError, IndexError):
        return {}


@functools.lru_cache(maxsize=None)
def _tags(path, size, mtime):
    return _probe(path)


def _file_tags(path):
    try:
        st = Path(path).stat()
    except OSError:
        return {}
    return _tags(str(path), st.st_size, st.st_mtime)


def hdr_kind(path):
    """"hlg", "pq" or "" (SDR)."""
    return HDR.get(_file_tags(path).get("color_transfer"), "")


def _pq(nits):
    y = (nits / 10000) ** (2610 / 16384)
    return ((3424 / 4096 + 2413 / 128 * y) / (1 + 2392 / 128 * y)) ** (2523 / 32)


def _pq_inv(signal):
    p = signal ** (32 / 2523)
    return 10000 * ((p - 3424 / 4096).clip(0) / (2413 / 128 - 2392 / 128 * p)) ** (16384 / 2610)


def to_sdr(rgb, kind):
    """(n, 3) array of BT.2020 HLG / PQ signal (0-1) -> BT.709 SDR signal."""
    import numpy as np
    if kind == "pq":
        nits = _pq_inv(rgb)
    else:
        a, b, c = 0.17883277, 0.28466892, 0.55991073
        scene = np.where(rgb <= 0.5, rgb ** 2 / 3, (np.exp((rgb - c) / a) + b) / 12)
        nits = PEAK * scene * (scene @ [0.2627, 0.6780, 0.0593])[:, None] ** 0.2
    rgb = nits @ np.array([[1.660491, -0.124550, -0.018151], [-0.587641, 1.132900, -0.100579],
                           [-0.072850, -0.008349, 1.118730]])
    # outside BT.709 (a negative channel): towards grey of the same luminance until it fits
    luma = (rgb @ [0.2126, 0.7152, 0.0722]).clip(0)[:, None]
    low = rgb.min(1, keepdims=True)
    rgb = np.where(low < 0, luma + (rgb - luma) * luma / (luma - low).clip(1e-9), rgb).clip(0)
    # BT.2390 EETF, as one factor for all channels so the hue stays
    top = rgb.max(1, keepdims=True)
    white = _pq(WHITE) / _pq(PEAK)
    knee = 1.5 * white - 0.5
    e = (_pq(top) / _pq(PEAK)).clip(0, 1)
    t = (e - knee) / (1 - knee)
    roll = ((2 * t ** 3 - 3 * t ** 2 + 1) * knee + (t ** 3 - 2 * t ** 2 + t) * (1 - knee)
            + (3 * t ** 2 - 2 * t ** 3) * white)
    out = _pq_inv(np.where(e < knee, e, roll) * _pq(PEAK))
    return (rgb * out / top.clip(1e-9) / WHITE).clip(0, 1) ** (1 / 2.4)


def _lut(kind):
    """Path of the conversion table, written on first use."""
    dst = LUT_DIR / f"{kind}_v{LUT_VERSION}.cube"
    if not dst.is_file():
        import numpy as np
        axis = np.linspace(0, 1, LUT_SIZE)
        b, g, r = np.meshgrid(axis, axis, axis, indexing="ij")  # red changes fastest
        table = to_sdr(np.stack([r, g, b], -1).reshape(-1, 3), kind)
        LUT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(f".{os.getpid()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(f"LUT_3D_SIZE {LUT_SIZE}\n")
            np.savetxt(f, table, fmt="%.5f")
        os.replace(tmp, dst)
    return dst


def filter_path(path):
    """A path as a filter option: escaped for the option parser, then for the graph parser."""
    option = re.sub(r"([\\':])", r"\\\1", Path(path).as_posix())
    return re.sub(r"([\\'\[\],;])", r"\\\1", option)


def sdr_filter(path):
    """Filter (no trailing comma) that turns the frames of `path` into SDR BT.709, or ""."""
    tags = _file_tags(path)
    kind = hdr_kind(path)
    if kind:
        try:
            return (f"scale=in_color_matrix=bt2020,format=gbrp16le,lut3d={filter_path(_lut(kind))}:"
                    f"interp=tetrahedral,scale={TO_709},format=yuv420p")
        except OSError as e:
            print(f"[color] WARNING: {Path(path).name} is HDR but its conversion table could not "
                  f"be written, colours will look pale: {e}")
    matrix = MATRIX.get(tags.get("color_space"), "bt709")
    if any(rgb in tags.get("pix_fmt", "") for rgb in ("rgb", "bgr", "gbr", "pal8")):
        return f"scale={TO_709},format=yuv420p"
    if matrix == "bt709" and tags.get("color_range") != "pc":
        return ""
    return f"scale=in_color_matrix={matrix}:{TO_709},format=yuv420p"


def frame_filter(path, crop, look=""):
    """Filter of a JPEG grabbed from `path`: crop/scale, SDR BT.709, colour look, JPEG colours."""
    return ",".join(f for f in (crop, sdr_filter(path), look, JPEG) if f)
