"""color: every picture that goes into a video becomes the same thing: 8-bit SDR BT.709.

Phones and cameras mix formats: BT.601 (phone JPEGs, older cameras), full range, HDR.
`sdr_filter(path)` returns the FFmpeg filter that really converts such a file, or "" when its
pixels are right already; a file without colour tags counts as BT.709 and is left alone.
"""
import functools
import json
import subprocess
from pathlib import Path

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


def sdr_filter(path):
    """Filter (no trailing comma) that turns the frames of `path` into SDR BT.709, or ""."""
    try:
        st = Path(path).stat()
    except OSError:
        return ""
    tags = _tags(str(path), st.st_size, st.st_mtime)
    matrix = MATRIX.get(tags.get("color_space"), "bt709")
    if any(rgb in tags.get("pix_fmt", "") for rgb in ("rgb", "bgr", "gbr", "pal8")):
        return f"scale={TO_709},format=yuv420p"
    if matrix == "bt709" and tags.get("color_range") != "pc":
        return ""
    return f"scale=in_color_matrix={matrix}:{TO_709},format=yuv420p"


def frame_filter(path, crop, look=""):
    """Filter of a JPEG grabbed from `path`: crop/scale, SDR BT.709, colour look, JPEG colours."""
    return ",".join(f for f in (crop, sdr_filter(path), look, JPEG) if f)
