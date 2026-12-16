"""meme_library: the local meme cutaway library in assets/memes/ (tag once, cache forever).

- `list_memes(project_root, workspace_dir)`: every .mp4/.mov/.webm/.gif clip, every
  .png/.jpg/.jpeg/.webp still image and every .mp3/.wav/.m4a sound effect in assets/memes/
  (`kind` "video" / "image" / "audio"), with its ffprobe duration (None for images), merged with
  the cached label/tags from workspace/memes_index.json.
- `meme_catalog(project_root, workspace_dir)`: the same list without any ffprobe call (cached or
  filename tags only) - cheap enough for the director's effect suggestions.
- `index_memes(project_root, workspace_dir, settings)`: each new (or changed) clip gets ONE
  lightweight Gemini Vision call on a single representative frame -> short `label` + 3-5 mood
  tags (awkward, shock, laugh, fail...). Without a Gemini key (or on an API error) the label
  and tags come from the filename; such entries are retried once a key is available. Sound
  effects have no frame: they are always tagged from the filename (no API call, never retried).

Memes are referenced from edit_plan.json as `"meme_after": {"file": "assets/memes/x.mp4",
"max_sec": 3.0}` (rendered by blocks/renderer.py: clips play as a cutaway capped at
renderer.meme_max_sec, still images are overlaid on the end of the scene for ~2.5 s, sound
effects are mixed over the end of the scene's own audio, capped at renderer.meme_max_sec, the
video is never cut). The folder is auto-created with a README and
its clips are git-ignored, so personal meme files never reach GitHub.

CLI:  python -m blocks.meme_library [list|index] [--json]
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

# Auto-rendered by the UI settings drawer. Read from settings["meme_library"].
SETTINGS_SCHEMA = {
    "ai_tagging": {"type": "bool", "default": True,
                   "label": "Tag new memes with Gemini Vision (one frame, one call per clip)"},
    "max_tags": {"type": "number", "default": 5, "label": "Mood tags per meme (3-5)"},
}
ROOT = Path(__file__).resolve().parent.parent
MEMES_DIR = Path("assets") / "memes"
INDEX_FILE = "memes_index.json"
VIDEO_EXTS = (".mp4", ".mov", ".webm", ".gif")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")   # still images: overlaid, never a cutaway
AUDIO_EXTS = (".mp3", ".wav", ".m4a")         # sound effects: mixed over the scene audio
EXTS = VIDEO_EXTS + IMAGE_EXTS + AUDIO_EXTS
GITIGNORE_BLOCK = ("# ---- Personal meme clips (blocks/meme_library.py) ----\n"
                   "assets/memes/*\n!assets/memes/README.txt\n!assets/memes/.gitkeep\n")
README = ("Drop short meme / reaction clips here (.mp4 .mov .webm .gif, ideally 1-3 s;\n"
          "longer clips are cut to the first 3 s) or still images (.png .jpg .jpeg .webp,\n"
          "shown as a small overlay for ~2.5 s) or sound effects (.mp3 .wav .m4a, mixed over\n"
          "the end of the scene's audio, cut to 3 s with a short fade-out).\n"
          "Index them with:  python -m blocks.meme_library index\n"
          "Use one after a scene in workspace/edit_plan.json:\n"
          '  "meme_after": {"file": "assets/memes/<name>.mp4", "max_sec": 3.0}\n'
          "These clips are git-ignored (personal media), only this README is committed.\n")
MOODS = ("awkward", "shock", "laugh", "fail", "cringe", "facepalm", "wow", "sad", "angry",
         "confused", "win", "celebrate", "suspense", "dramatic", "sarcastic", "deadpan",
         "panic", "silence", "applause", "nope")
# filename words -> mood (fallback tagging without an API key)
WORD_MOODS = {"awkward": "awkward", "blink": "awkward", "stare": "awkward", "cricket": "silence",
              "shock": "shock", "surpris": "shock", "omg": "shock", "gasp": "shock",
              "wow": "wow", "laugh": "laugh", "lol": "laugh", "haha": "laugh", "lmao": "laugh",
              "fail": "fail", "bruh": "fail", "oops": "fail", "cringe": "cringe",
              "facepalm": "facepalm", "sad": "sad", "cry": "sad", "violin": "sad",
              "angry": "angry", "rage": "angry", "confus": "confused", "what": "confused",
              "huh": "confused", "win": "win", "success": "win", "nice": "win",
              "party": "celebrate", "celebrat": "celebrate", "dance": "celebrate",
              "suspense": "suspense", "dun": "dramatic", "drama": "dramatic",
              "zoom": "dramatic", "sarcas": "sarcastic", "slow_clap": "sarcastic",
              "deadpan": "deadpan", "panic": "panic", "run": "panic", "nope": "nope",
              "no": "nope", "clap": "applause", "applause": "applause",
              # typical sound-effect file names
              "boom": "shock", "vine": "shock", "trombone": "fail",
              "buzzer": "fail", "wrong": "fail", "scratch": "awkward", "rimshot": "laugh",
              "badum": "laugh", "airhorn": "celebrate", "horn": "celebrate", "tada": "win",
              "ding": "win", "correct": "win", "whoosh": "dramatic", "drum": "suspense",
              "tension": "suspense", "silence": "silence", "sitcom": "laugh", "boo": "nope",
              # Turkish names, without their dots and tails
              "sok": "shock", "saskin": "shock", "kahkaha": "laugh", "gulme": "laugh", "gulen": "laugh",
              "gulus": "laugh", "komik": "laugh", "aglama": "sad", "aglayan": "sad", "uzgun": "sad",
              "huzun": "sad", "kizgin": "angry", "sinirli": "angry", "alkis": "applause", "panik": "panic",
              "zafer": "win", "basari": "win", "kazan": "win", "kutlama": "celebrate", "dans": "celebrate",
              "garip": "awkward", "tuhaf": "awkward", "sessiz": "silence", "gerilim": "suspense",
              "davul": "suspense", "hayir": "nope", "hata": "fail",
              "kazandi": "win", "kazandik": "win", "hatalar": "fail", "sinirliyim": "angry", "drumroll": "suspense"}
WHOLE = {"hata", "hayir", "kazan", "kazandi", "sinirli", "drum", "tada"}  # also inside Hatay, Bodrum, ortada ...
PROMPT = ("This is a frame from a short meme / reaction clip a video editor drops in as a "
          "comedic cutaway. Return JSON with 'label': a short lowercase English label (2-5 "
          "words, e.g. 'awkward side blink') and 'tags': {n} lowercase single-word mood tags "
          "for when to use it, preferably from {moods}.")


def _cfg(settings):
    user = (settings or {}).get("meme_library", {})
    return {k: user.get(k, v["default"]) for k, v in SETTINGS_SCHEMA.items()}


# ---------------------------------------------------------------- folder / index -----------
def ensure_meme_folder(project_root=ROOT):
    """Create assets/memes/ (with README.txt + .gitkeep) and make sure its clips are
    git-ignored. Idempotent. Returns the folder path."""
    root = Path(project_root)
    folder = root / MEMES_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / ".gitkeep").touch(exist_ok=True)
    if not (folder / "README.txt").exists():
        (folder / "README.txt").write_text(README, encoding="utf-8")
    gi = root / ".gitignore"
    try:
        text = gi.read_text(encoding="utf-8") if gi.exists() else ""
        if "assets/memes/*" not in text.splitlines():
            gi.write_text(text + ("\n" if text and not text.endswith("\n") else "")
                          + ("\n" if text else "") + GITIGNORE_BLOCK, encoding="utf-8")
    except OSError as e:
        print(f"[meme_library] WARNING: could not update .gitignore: {e}")
    return folder


def _load_index(workspace_dir):
    try:
        data = json.loads((Path(workspace_dir) / INDEX_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data.get("memes"), dict) else {"memes": {}}
    except (OSError, ValueError, AttributeError):
        return {"memes": {}}


def _save_index(workspace_dir, data):
    path = Path(workspace_dir) / INDEX_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _sig(path):
    st = path.stat()
    return {"size": st.st_size, "mtime": round(st.st_mtime, 3)}


def _duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, encoding="utf-8", errors="replace").stdout
    try:
        return round(float(out.strip()), 3)
    except ValueError:
        return None


def _scan(project_root):
    folder = ensure_meme_folder(project_root)
    return sorted((p for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in EXTS and not p.name.startswith(".")),
                  key=lambda p: p.name.lower())


def _key(path, project_root):
    """Index key = the path used in edit_plan.json (relative to the project, forward slashes)."""
    return path.relative_to(Path(project_root)).as_posix()


def is_image(path):
    """True for still-image memes (.png/.jpg/.jpeg/.webp): overlaid, not played as a clip."""
    return Path(str(path)).suffix.lower() in IMAGE_EXTS


def is_audio(path):
    """True for sound-effect memes (.mp3/.wav/.m4a): mixed over the scene audio, no picture."""
    return Path(str(path)).suffix.lower() in AUDIO_EXTS


def kind_of(path):
    """"image" | "audio" | "video" for a meme file."""
    return "image" if is_image(path) else "audio" if is_audio(path) else "video"


def list_memes(project_root=ROOT, workspace_dir=None):
    """[{file, name, kind, duration, label, tags, indexed, source}] for every meme on disk.
    kind = "image" (duration None), "audio" or "video". `indexed` is False for new or changed
    files."""
    project_root = Path(project_root)
    data = _load_index(workspace_dir or project_root / "workspace")
    out = []
    for p in _scan(project_root):
        key, entry = _key(p, project_root), None
        cached = data["memes"].get(key) or {}
        if cached.get("sig") == _sig(p):
            entry = cached
        img = is_image(p)
        out.append({"file": key, "name": p.name, "kind": kind_of(p),
                    "duration": None if img else (entry or {}).get("duration") or _duration(p),
                    "label": (entry or {}).get("label") or _filename_label(p),
                    "tags": (entry or {}).get("tags") or [],
                    "indexed": entry is not None,
                    "source": (entry or {}).get("source")})
    return out


def meme_catalog(project_root=ROOT, workspace_dir=None, n=5):
    """[{file, kind, label, tags}] of every meme on disk, without ffprobe: cached tags when the
    file is unchanged, else filename-derived mood tags. [] when the folder is empty/missing."""
    project_root = Path(project_root)
    folder = project_root / MEMES_DIR
    if not folder.is_dir():
        return []
    data = _load_index(workspace_dir or project_root / "workspace")
    out = []
    for p in sorted(folder.iterdir(), key=lambda q: q.name.lower()):
        if not (p.is_file() and p.suffix.lower() in EXTS and not p.name.startswith(".")):
            continue
        key = _key(p, project_root)
        cached = data["memes"].get(key) or {}
        fresh = cached.get("sig") == _sig(p)
        out.append({"file": key, "kind": kind_of(p),
                    "label": (fresh and cached.get("label")) or _filename_label(p),
                    "tags": (fresh and cached.get("tags")) or _filename_tags(p, n)})
    return out


# ---------------------------------------------------------------- tagging ------------------
def _words(path):
    name = unicodedata.normalize("NFC", path.stem).replace("İ", "i").lower()
    return [w for w in re.split(r"[\W_]+", name) if w]


def _filename_label(path):
    return " ".join(_words(path)) or path.stem


def _filename_tags(path, n):
    plain = unicodedata.normalize("NFD", "_".join(_words(path)).replace("sınırlı", "").replace("ı", "i"))  # sınırlı (limited) is not sinirli (angry)
    stem = "".join(c for c in plain if not unicodedata.combining(c))
    words, tags = stem.split("_"), []
    for word, mood in WORD_MOODS.items():
        hit = word in words if len(word) <= 3 or word in WHOLE else word in stem
        if hit and mood not in tags:
            tags.append(mood)
    fillers = ("sfx", "reaction", "funny") if is_audio(path) else ("reaction", "funny", "cutaway")
    for filler in fillers:  # always 3+ tags
        if len(tags) >= 3:
            break
        if filler not in tags:
            tags.append(filler)
    return tags[:n]


def _frame_jpeg(path, duration, tmp_dir):
    """One representative frame (middle of the clip, 480 px wide) as JPEG bytes, or None."""
    from blocks.color import frame_filter
    dst = Path(tmp_dir) / "frame.jpg"
    at = max(0.0, (duration or 0) / 2)
    for ss in (at, 0.0):  # some GIFs/webm refuse a seek: retry from the first frame
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{ss:.3f}", "-i", str(path),
                            "-frames:v", "1", "-vf", frame_filter(path, "scale=480:-2"), "-q:v", "4", str(dst)],
                           capture_output=True)
        if r.returncode == 0 and dst.is_file() and dst.stat().st_size:
            return dst.read_bytes()
    return None


def _gemini_tags(provider, jpeg, n):
    """ONE Gemini Vision call on a single frame -> (label, tags)."""
    from google.genai import types
    schema = {"type": "object",
              "properties": {"label": {"type": "string"},
                             "tags": {"type": "array", "items": {"type": "string"}}},
              "required": ["label", "tags"]}
    resp = provider.client.models.generate_content(
        model=provider.model,
        contents=[types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"),
                  PROMPT.format(n=n, moods=", ".join(MOODS))],
        config=types.GenerateContentConfig(
            response_mime_type="application/json", response_schema=schema, temperature=0.2,
            media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW))
    data = json.loads(resp.text)
    tags = [str(t).strip().replace("İ", "i").lower().lstrip("#").replace(" ", "_") for t in data.get("tags", [])]
    tags = list(dict.fromkeys(t for t in tags if t))[:n]
    label = " ".join(str(data.get("label", "")).split())[:60]
    if not label or not tags:
        raise ValueError("empty label/tags in response")
    return label.lower(), tags


def index_memes(project_root=ROOT, workspace_dir=None, settings=None):
    """Tag every new/changed meme once (Gemini on one frame, filename fallback) and save
    workspace/memes_index.json. Entries of deleted files are pruned. Returns list_memes()."""
    project_root = Path(project_root)
    workspace_dir = Path(workspace_dir or project_root / "workspace")
    cfg = _cfg(settings)
    n = min(max(int(cfg["max_tags"]), 3), 5)
    data = _load_index(workspace_dir)
    files = _scan(project_root)
    keys = {_key(p, project_root) for p in files}
    pruned = [k for k in data["memes"] if k not in keys]
    for k in pruned:
        data["memes"].pop(k)
    provider, why = None, "AI tagging disabled in settings"
    stale, retry = [], []  # new/changed files | filename-fallback entries (retried with a key)
    for p in files:
        cached = data["memes"].get(_key(p, project_root)) or {}
        if cached.get("sig") != _sig(p):
            stale.append(p)
        elif cached.get("source") == "filename" and not is_audio(p):  # audio: no frame to tag
            retry.append(p)
    if (stale or retry) and cfg["ai_tagging"]:
        try:
            from providers import get_provider  # lazy: no API client unless there is work
            provider = get_provider(settings or {}, "gemini")
        except Exception as e:  # no key / SDK missing
            why = str(e).splitlines()[0][:120] if str(e) else type(e).__name__
    todo = stale + (retry if provider else [])
    print(f"[meme_library] {len(files)} meme(s) in {MEMES_DIR.as_posix()}/, "
          f"{len(todo)} to index" + (f", {len(pruned)} removed" if pruned else ""))
    if todo and provider is None:
        print(f"[meme_library] Gemini unavailable ({why}): filename-based labels/tags")
    changed = bool(pruned)
    for p in files:  # a name costs nothing to read: follow the rules of this version
        entry = data["memes"].get(_key(p, project_root)) or {}
        now = {"label": _filename_label(p), "tags": _filename_tags(p, n)}
        if entry.get("source") == "filename" and any(entry.get(k) != v for k, v in now.items()):
            entry.update(now)
            changed = True
    for p in todo:
        key = _key(p, project_root)
        dur = None if is_image(p) else _duration(p)
        label, tags, source = _filename_label(p), _filename_tags(p, n), "filename"
        if provider and not is_audio(p):  # sound effects: filename tags, no API call
            with tempfile.TemporaryDirectory() as tmp:
                jpeg = _frame_jpeg(p, dur, tmp)
            try:
                if not jpeg:
                    raise RuntimeError("could not extract a frame")
                label, tags = _gemini_tags(provider, jpeg, n)
                source = "gemini"
            except Exception as e:
                print(f"[meme_library] {p.name}: Gemini tagging failed "
                      f"({str(e).splitlines()[0][:100] if str(e) else type(e).__name__}), "
                      f"filename fallback")
        data["memes"][key] = {"sig": _sig(p), "duration": dur, "label": label, "tags": tags,
                              "source": source}
        changed = True
        print(f"[meme_library] {p.name}: '{label}' {' '.join('#' + t for t in tags)} "
              f"[{source}]")
        _save_index(workspace_dir, data)  # incremental
    if changed or not (workspace_dir / INDEX_FILE).exists():
        _save_index(workspace_dir, data)
    return list_memes(project_root, workspace_dir)


def run(settings, mode, input_dir, workspace, index):
    """Orchestrator entry point: index new memes (media_index.json is untouched)."""
    index_memes(ROOT, workspace, settings)
    return index


# ---------------------------------------------------------------- CLI ----------------------
def _main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m blocks.meme_library",
                                 description="List / index meme cutaway clips in assets/memes/.")
    ap.add_argument("action", nargs="?", choices=("list", "index"), default="list")
    ap.add_argument("--project", default=str(ROOT), help="project folder (default: this repo)")
    ap.add_argument("--workspace", default=None, help="workspace folder (default: <project>/"
                                                      "workspace)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args(argv)
    project = Path(a.project).expanduser().resolve()
    workspace = Path(a.workspace).expanduser().resolve() if a.workspace else project / "workspace"
    if a.action == "index":
        try:
            settings = json.loads((project / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            settings = {}
        memes = index_memes(project, workspace, settings)
    else:
        memes = list_memes(project, workspace)
    if a.json:
        print(json.dumps(memes, indent=2, ensure_ascii=False))
    elif not memes:
        print(f"[meme_library] no memes yet: drop .mp4/.mov/.webm/.gif clips, "
              f".png/.jpg/.jpeg/.webp images or .mp3/.wav/.m4a sound effects into {(project / MEMES_DIR).as_posix()}/")
    else:
        for m in memes:
            dur = "image" if m["kind"] == "image" else \
                f"{m['duration']:.1f}s" if m["duration"] else "?s"
            tags = " ".join("#" + t for t in m["tags"]) or "(not indexed)"
            print(f"  {m['file']:<40} {dur:>6}  {m['label']:<28} {tags}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
