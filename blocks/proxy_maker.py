"""proxy_maker: scan input folder, build 360p proxies, record metadata in media_index.json.

Raw files are only read, never copied. Proxies go to workspace/proxies/.
"""
import hashlib
import json
import subprocess
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov"}  # matched case-insensitively

# Auto-rendered by the UI settings drawer. "key" is read from settings["storage"].
SETTINGS_SCHEMA = {
    "proxy_resolution": {"type": "choice", "options": ["240p", "360p", "480p"],
                         "default": "360p", "label": "Proxy resolution"},
    "auto_flag_bad_clips": {"type": "bool", "default": True,
                            "label": "Flag bad clips (e.g. too_short)"},
    "min_clip_seconds": {"type": "number", "default": 1.5,
                         "label": "Clips shorter than this are flagged too_short"},
}


def _cfg(settings):
    """Merge schema defaults with user values from settings['storage']."""
    user = settings.get("storage", {})
    return {k: user.get(k, v["default"]) for k, v in SETTINGS_SCHEMA.items()}


def _probe(path):
    """Return (duration_s, width, height) using ffprobe, or None if unreadable."""
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_entries", "stream=width,height:stream_side_data=rotation:format=duration",
           "-of", "json", str(path)]
    try:
        out = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
        st = out["streams"][0]
        w, h = st["width"], st["height"]
        rot = next((abs(int(d["rotation"])) for d in st.get("side_data_list", [])
                    if "rotation" in d), 0)
        if rot in (90, 270):  # phone portrait clips: swap to display orientation
            w, h = h, w
        return float(out["format"]["duration"]), w, h
    except (subprocess.CalledProcessError, KeyError, IndexError, ValueError):
        return None


def _make_proxy(src, dst, height):
    """Hardware-accelerated (VideoToolbox) low-res proxy. Returns True on success."""
    tmp = dst.with_suffix(".part.mp4")  # avoid leaving a corrupt proxy that looks cached
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src),
           "-vf", f"scale=-2:{height}", "-c:v", "h264_videotoolbox", "-b:v", "800k",
           "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", str(tmp)]
    if subprocess.run(cmd).returncode != 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.rename(dst)
    return True


def run(settings, mode, input_dir, workspace, index):
    """Block entry point. Mutates and returns `index` (the media_index dict)."""
    cfg = _cfg(settings)
    height = int(str(cfg["proxy_resolution"]).rstrip("p"))
    proxy_dir = Path(workspace) / "proxies"
    proxy_dir.mkdir(parents=True, exist_ok=True)

    files = sorted(p for p in Path(input_dir).expanduser().rglob("*")
                   if p.suffix.lower() in VIDEO_EXTS and not p.name.startswith("."))
    print(f"[proxy_maker] {len(files)} video file(s) found")

    for src in files:
        src = src.resolve()
        # Stable ID from the absolute path so re-runs hit the cache.
        clip_id = hashlib.sha1(str(src).encode()).hexdigest()[:10]
        proxy = proxy_dir / f"{clip_id}_{height}p.mp4"
        entry = index["clips"].setdefault(clip_id, {})

        if not proxy.exists():
            print(f"[proxy_maker] encoding {src.name}")
            if not _make_proxy(src, proxy, height):
                print(f"[proxy_maker] FAILED {src.name}, skipping")
                index["clips"].pop(clip_id, None)
                continue
        else:
            print(f"[proxy_maker] cached  {src.name}")

        if "duration" not in entry:  # metadata is also cached
            meta = _probe(src)
            if meta is None:
                print(f"[proxy_maker] unreadable metadata for {src.name}, skipping")
                index["clips"].pop(clip_id, None)
                continue
            entry["duration"], entry["width"], entry["height"] = meta

        entry.update(path=str(src), proxy_path=str(proxy))
        entry.setdefault("tags", [])  # filled later by media_tagger
        flags = set(entry.get("flags", []))
        if cfg["auto_flag_bad_clips"]:
            (flags.add if entry["duration"] < cfg["min_clip_seconds"] else flags.discard)("too_short")
        entry["flags"] = sorted(flags)
    return index


def cleanup(workspace):
    """One-click proxy cleanup: delete proxies and drop their paths from the index."""
    proxy_dir = Path(workspace) / "proxies"
    for p in proxy_dir.glob("*.mp4"):
        p.unlink()
    idx_path = Path(workspace) / "media_index.json"
    if idx_path.exists():
        idx = json.loads(idx_path.read_text())
        for c in idx.get("clips", {}).values():
            c.pop("proxy_path", None)
        idx_path.write_text(json.dumps(idx, indent=2, ensure_ascii=False))
