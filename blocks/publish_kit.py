"""publish_kit: YouTube Publish Kit for the rendered long video (post-render tool).

Run after the renderer: `python -m blocks.publish_kit` or `generate_publish_kit(...)`.
Writes workspace/outputs/publish_kit.json + workspace/outputs/thumbnails/thumb_XX.jpg.
Source video: final_4k.mp4 when it matches the edit plan (crisper frames), else final_draft.mp4.

- Chapters (0 tokens): exact timestamps from edit_plan.json scene durations, using the same
  frame-rounded scene lengths and bumper rules as renderer.py, so they match the render.
  A scene with an on-screen title starts a chapter of that name.
  The first chapter starts at 00:00 and every chapter is >= 10 s (YouTube rules; shorter ones
  are merged into a neighbour). Chapter titles are polished by the metadata call (typos fixed).
- Metadata (ONE Gemini text call, no video) guided by publishing_playbook.md + channel DNA:
  5 natural, spoken-style 50-60 char titles in the primary language (+ English adaptation),
  4-5 punchy 2-4 word `thumbnail_texts`, a ready-to-paste description (the exact chapter list
  is appended deterministically) and 15-20 search tags. No GEMINI_API_KEY / API failure ->
  clean fallback (chapters, description skeleton, deterministic tags, thumbnails) + note.
- Thumbnails (0 tokens): each mid-scene candidate window (starred Key Shots first, cut/fade
  edges and bumpers excluded) is sampled at 3-4 nearby frames (+-1.5 s); the sharpest,
  best-exposed non-transition frame wins, and the best 4-5 are exported as 1920x1080 JPGs.
- `capture_thumbnail_frame(ws, t)`: exact 16:9 frame at any paused timestamp (same video
  choice as the kit: final_4k.mp4 when it matches the edit plan, else final_draft.mp4) ->
  thumbnails/capture_<ms>.jpg, appended to publish_kit.json.
- `design_thumbnail(ws, frame, text, mode)`: "ai_design" (Gemini image editing, falls back
  to local styling with a fallback_note), "local_styled" (Pillow: contrast/colour boost,
  vignette, bold outlined Turkish-safe text, 0 tokens) or "raw" -> thumbnails/designed_<stem>.jpg
  (a fallback never overwrites an existing design: it goes to designed_<stem>_local.jpg).
- A new design moves the AI design it replaces to thumbnails/archive/<time>/.
- Regenerating moves the previous thumb_* frames and their designs to thumbnails/archive/<time>/
  only after the new frames exist.

Shared helpers (timeline, transcripts, channel DNA, Gemini JSON call) are reused by
blocks/reels_maker.py.
"""
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # `providers` must import when run from anywhere
    sys.path.insert(0, str(ROOT))

# Read from settings["publish_kit"]; auto-rendered by the UI settings drawer.
SETTINGS_SCHEMA = {
    "thumbnail_count": {"type": "choice", "options": [4, 5], "default": 5,
                        "label": "Thumbnail candidates to export"},
    "tag_count": {"type": "number", "default": 18, "label": "YouTube tags (15-20)"},
    "thumbnail_mode": {"type": "choice", "options": ["ai_design", "local_styled", "raw"],
                       "default": "ai_design",
                       "label": "Thumbnail designer (AI design falls back to local styling)"},
    "image_model": {"type": "text", "default": "gemini-3.1-flash-image",
                    "label": "Gemini image model for AI thumbnail design"},
    "thumbnail_font": {"type": "text", "default": "",
                       "label": "Thumbnail font file (empty = auto-detect a bold system font)"},
    "playbook_path": {"type": "text", "default": "publishing_playbook.md",
                      "label": "Publishing playbook (titles, thumbnails, reels rules)"},
}
THUMBNAIL_MODES = ("ai_design", "local_styled", "raw")
IMAGE_MODEL_FALLBACKS = ("gemini-3.1-flash-image", "gemini-2.5-flash-image")
PLAYBOOK_DEFAULT = "publishing_playbook.md"
BUMPERS = ("intro", "outro")
CHANNEL_DNA_EXAMPLE = "channel_dna.example.md"
MIN_CHAPTER_S = 10.0          # YouTube: every chapter >= 10 s
MIN_YT_CHAPTERS = 3           # YouTube only activates chapters with >= 3 entries
EDGE_S = 0.8                  # never sample this close to a cut (fades, transitions, blur)
THUMB_GAP_S = 20.0            # picked thumbnails are at least this far apart
THUMB_SIZE = (1920, 1080)
PROBE_W, PROBE_H = 320, 180
WINDOW_OFFSETS = (-1.5, -0.5, 0.5, 1.5)   # nearby frames sampled per candidate window
TRANSITION_DIFF = 38.0        # mean abs luma diff vs. both neighbours -> cut / flash / dissolve
CLIP_FRAC_MAX = 0.35          # > 35% crushed or blown pixels = badly exposed
KEY_BONUS = 0.35              # weight of the placed Key Shot in the thumbnail score
KEY_REUSE = 0.3               # share of that bonus for other footage of a starred clip
TRANSCRIPT_BUDGET = 9000      # chars of kept speech sent to Gemini
TAGS_MAX_CHARS = 480          # YouTube limit is 500 incl. separators
GEMINI_RETRIES, GEMINI_BACKOFF_S = 2, 5   # transient 429/503 only
LANG_NAMES = {"tr": "Turkish", "en": "English", "de": "German", "es": "Spanish",
              "fr": "French", "it": "Italian", "pt": "Portuguese", "ru": "Russian",
              "ar": "Arabic", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
              "nl": "Dutch", "pl": "Polish", "th": "Thai", "id": "Indonesian"}
CHAPTERS_HEADER = {"tr": "Bölümler", "en": "Chapters", "de": "Kapitel", "es": "Capítulos",
                   "fr": "Chapitres", "it": "Capitoli", "pt": "Capítulos"}

MUSIC_HEADER = {"tr": "Müzik", "en": "Music", "de": "Musik", "es": "Música", "fr": "Musique", "it": "Musica",
                "pt": "Música"}

CHAPTER_WORD = {"tr": "Bölüm", "de": "Kapitel", "es": "Capítulo", "fr": "Chapitre", "it": "Capitolo",
                "pt": "Capítulo"}

METADATA_PROMPT = """You write YouTube publishing metadata for a creator's finished video.
Stay true to the creator's voice (CHANNEL DNA) and follow the PUBLISHING PLAYBOOK strictly:
natural, friend-to-friend spoken language, no robotic or clickbait clichés, no fake urgency,
no emoji spam, no "like/subscribe" begging.

PRIMARY LANGUAGE: {lang_name} ({lang})

PUBLISHING PLAYBOOK:
{playbook}

BANNED PHRASES (never use them anywhere - titles, description, chapters, thumbnail texts):
{banned}

CHANNEL DNA:
{dna}

CHAPTERS (final video timeline, numbered; titles may contain transcription typos):
{chapters}

VISUAL TAGS (most frequent): {tags}

KEPT SPEECH (what viewers actually hear, in order; speech-to-text output, so place names and
brands may be misspelled - correct them from context, never copy a typo):
{speech}

Return JSON:
- "titles": exactly 5 distinct title ideas. "title" in {lang_name}: 50-60 characters (hard
  max 70), main topic/place within the first 4-5 words, sounds like something the creator
  would say out loud to a friend, specific to what really happens; vary the 5 ideas (different
  angles and openings, not the same sentence reworded); "en" = a natural English
  adaptation of the same idea (not a word-for-word translation).
- "thumbnail_texts": 6 punchy thumbnail overlay texts in {lang_name}, 2-4 words each (upper
  case is fine here), carrying curiosity or emotion that matches the video's vibe. They must
  complement the titles (the feeling / twist, not the context), never reuse a title's words.
- "chapter_titles": one polished title per chapter above, same order and count, in
  {lang_name}, max 45 characters, natural wording, place names spelled correctly.
- "description": a ready-to-paste YouTube description in {lang_name}: 2 short paragraphs
  (what happens + honest takeaway, in the creator's tone), then up to 3 relevant hashtags on
  the last line. Do NOT include timestamps or a chapter list (they are appended automatically).
- "tags": 18 YouTube search tags, a mix of {lang_name} and English, lowercase, no '#',
  correctly spelled, specific (places, activities, experiences) before generic ones."""

METADATA_SCHEMA = {
    "type": "object",
    "properties": {
        "titles": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "en": {"type": "string"}},
            "required": ["title", "en"]}},
        "thumbnail_texts": {"type": "array", "items": {"type": "string"}},
        "chapter_titles": {"type": "array", "items": {"type": "string"}},
        "description": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["titles", "thumbnail_texts", "chapter_titles", "description", "tags"],
}


# ---------------------------------------------------------------- shared helpers ----------
def load_settings(path=None):
    try:
        return json.loads(Path(path or ROOT / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def block_cfg(settings, section, schema):
    user = settings.get(section, {}) or {}
    return {k: user.get(k, v["default"]) for k, v in schema.items()}


def primary_language(settings):
    return (settings.get("general", {}).get("language")
            or settings.get("transcriber", {}).get("language") or "en")


def ffprobe_duration(path):
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)], capture_output=True, encoding="utf-8", errors="replace").stdout
        return float(out.strip())
    except (FileNotFoundError, ValueError):  # no ffprobe on PATH: callers add a note
        return None


def fmt_ts(sec):
    """YouTube timestamp: M:SS-style 'MM:SS' (or 'H:MM:SS' past one hour)."""
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _bumper_file(name, settings):
    """Same resolution rule as renderer._source for settings intro/outro bumpers."""
    p = str(settings.get(name, {}).get("file_path") or "").strip()
    if not p:
        return None
    p = ROOT / Path(p).expanduser()  # absolute paths survive the join unchanged
    return p if p.is_file() else None


PRIVACY_TAGS = ("child_visible", "plate_visible")  # as in providers/gemini_provider.py


def _split_privacy(tags):
    """The tagger's privacy warnings are no subjects: they never become hashtags or YouTube tags."""
    tags = tags or []
    return {"tags": [t for t in tags if t not in PRIVACY_TAGS], "private": any(t in PRIVACY_TAGS for t in tags)}


def privacy_note(timeline):
    """Where the finished video needs a look before it is published, as a list of notes."""
    at = sorted({math.floor(e["t0"]) for sc in timeline for e in [sc, *sc["overlays"]] if e.get("private")})
    more = f" and {len(at) - 12} more" if len(at) > 12 else ""
    return [f"privacy: a child's face or a readable plate may be visible at {', '.join(map(fmt_ts, at[:12]))}{more}; "
            "blur it before publishing"] if at else []


def build_timeline(plan, settings):
    """Every rendered scene with its exact [t0, t1) in final_draft.mp4.

    Mirrors renderer.py: bumpers that are disabled / have no file are left out, each scene
    lasts round(length * fps) / fps seconds, chapters are concatenated back to back. A video
    meme cutaway (meme_after / meme_insert) adds its own role "meme" entry after its scene;
    image and sound-effect memes add no time."""
    from blocks import renderer
    fps = int(settings.get("renderer", {}).get("fps", 30) or 30)
    rcfg = settings.get("renderer", {}) or {}
    meme_cap = renderer._pos(rcfg.get("meme_max_sec"), renderer.MEME_MAX_S)
    image_sec = renderer._pos(rcfg.get("image_meme_sec"), renderer.IMAGE_MEME_S)
    off = {b for b in BUMPERS
           if not settings.get(b, {}).get("enabled", True) or _bumper_file(b, settings) is None}
    timeline, t = [], 0.0
    for ch in plan.get("chapters", []):
        for s in ch.get("scenes", []):
            if s["clip_id"] in off:
                continue
            length = max(1, round((s["end"] - s["start"]) * fps)) / fps
            overlays = []
            text, style = renderer._scene_caption(s) or ("", "")
            if s.get("role") == "a_roll":
                for o in s.get("overlays", []):
                    o0 = t + o["offset_sec"]
                    overlays.append({"clip_id": o["clip_id"], "t0": o0,
                                     "t1": min(t + length, o0 + o["duration"]),
                                     **_split_privacy(o.get("tags"))})
            timeline.append({
                "scene_id": s["scene_id"], "chapter_id": ch["chapter_id"],
                "chapter_title": ch.get("title", ""), "clip_id": s["clip_id"],
                "role": s.get("role"), "src_start": s["start"], "src_end": s["end"],
                "t0": t, "t1": t + length, **_split_privacy(s.get("tags")),
                "key_shot": s.get("key_shot"), "muted": bool(s.get("mute_original_audio")),
                "caption": text, "heading": text if style == "title" else "", "overlays": overlays})
            t += length
            meme = renderer._scene_meme(s, meme_cap, image_sec)
            if meme and not renderer._is_image(meme[0]) and not renderer._is_audio(meme[0]):
                full = ffprobe_duration(meme[0])  # same length rule as renderer._render_meme
                mlen = max(1, round((min(full, meme[1]) if full else meme[1]) * fps)) / fps
                timeline.append({
                    "scene_id": f"{s['scene_id']}_meme", "chapter_id": ch["chapter_id"],
                    "chapter_title": ch.get("title", ""), "clip_id": meme[0].name,
                    "role": "meme", "src_start": 0.0, "src_end": mlen, "t0": t,
                    "t1": t + mlen, "tags": [], "key_shot": None, "muted": False,
                    "overlays": []})
                t += mlen
    return timeline


def load_segments(workspace, index, clip_id):
    """Transcript segments of a raw clip: workspace/transcripts/<clip_id>.json if present,
    else the transcriber's cache in media_index.json."""
    f = Path(workspace) / "transcripts" / f"{clip_id}.json"
    segs = None
    if f.is_file():
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
            segs = raw.get("segments") if isinstance(raw, dict) else raw
        except (OSError, ValueError):
            segs = None
    if segs is None:
        segs = index.get("clips", {}).get(clip_id, {}).get("transcript_segments") or []
    return [s for s in segs if s.get("text", "").strip() and s["end"] > s["start"]]


def timed_words(text, t0, t1):
    """[(start, end, word)]: word times estimated from the share of characters."""
    words = text.split()
    total = sum(len(w) + 1 for w in words) or 1
    out, t = [], t0
    for w in words:
        end = t + (t1 - t0) * (len(w) + 1) / total
        out.append((t, end, w))
        t = end
    return out


def timeline_speech(timeline, workspace, index):
    """Audible speech mapped onto the final timeline: [{t0, t1, text, scene_id, ...}].
    Only a_roll scenes (b_roll audio is music/muted, bumper transcripts are noise)."""
    cache, out = {}, []
    for sc in timeline:
        if sc["role"] != "a_roll" or sc["muted"]:
            continue
        segs = cache.setdefault(sc["clip_id"], load_segments(workspace, index, sc["clip_id"]))
        for g in segs:
            a, b = max(g["start"], sc["src_start"]), min(g["end"], sc["src_end"])
            if b - a < 0.2:
                continue
            # a cut or split inside a sentence keeps only the words said on this side of it
            text = " ".join(w for x, z, w in timed_words(g["text"], g["start"], g["end"])
                            if a <= (x + z) / 2 < b)
            if not text:
                continue
            t0 = sc["t0"] + (a - sc["src_start"])
            out.append({"t0": t0, "t1": min(sc["t1"], t0 + (b - a)),
                        "text": text, "scene_id": sc["scene_id"],
                        "chapter_id": sc["chapter_id"], "clip_id": sc["clip_id"]})
    out.sort(key=lambda x: x["t0"])
    return out


def load_doc(path):
    """Markdown guide as compact text (HTML comments stripped), "" if missing."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return "\n".join(ln.strip() for ln in text.splitlines() if ln.strip())


def load_channel_dna(settings, channel_dna_path=None):
    """(text, source path): explicit path -> settings ai_director.channel_dna_path
    (default channel_dna.md) -> channel_dna.example.md -> ("", None)."""
    cands = [channel_dna_path,
             settings.get("ai_director", {}).get("channel_dna_path") or "channel_dna.md",
             CHANNEL_DNA_EXAMPLE]
    for c in cands:
        if not c:
            continue
        p = Path(c).expanduser()
        p = p if p.is_absolute() else ROOT / p
        text = load_doc(p)
        if text:
            return text, str(p)
    return "", None


def load_playbook(settings, path=None):
    """(text, source path) of publishing_playbook.md: explicit path -> settings
    publish_kit.playbook_path -> project-root default -> ("", None)."""
    for c in (path, (settings.get("publish_kit") or {}).get("playbook_path"), PLAYBOOK_DEFAULT):
        if not c:
            continue
        p = Path(c).expanduser()
        p = p if p.is_absolute() else ROOT / p
        text = load_doc(p)
        if text:
            return text, str(p)
    return "", None


def banned_phrases(playbook):
    """Quoted phrases on the playbook's "Banned ..." line(s), lower-cased."""
    out = []
    for ln in playbook.splitlines():
        if re.search(r"banned", ln, re.I):
            out += [_fold(m.strip()) for m in re.findall(r"\"([^\"]{3,})\"", ln)]
    return out


def gemini_json(settings, prompt, schema, temperature=0.6):
    """ONE Gemini text call with a JSON schema, using the same provider/model config as the
    rest of the pipeline (providers/gemini_provider.py, settings ai.gemini_model, .env key).
    Raises on missing key / API error so callers can fall back."""
    from google.genai import types
    from providers import get_provider
    provider = get_provider(settings, "gemini")
    config = types.GenerateContentConfig(response_mime_type="application/json",
                                         response_schema=schema, temperature=temperature)
    for attempt in range(GEMINI_RETRIES + 1):
        try:
            resp = provider.client.models.generate_content(model=provider.model,
                                                           contents=prompt, config=config)
            return json.loads(resp.text), provider.model
        except Exception as e:  # retry only transient overload / rate-limit errors
            if attempt >= GEMINI_RETRIES or not re.search(r"\b(429|500|503|UNAVAILABLE|"
                                                          r"RESOURCE_EXHAUSTED)\b", str(e)):
                raise
            print(f"[gemini] busy ({str(e)[:60]}...), retrying in {GEMINI_BACKOFF_S}s")
            time.sleep(GEMINI_BACKOFF_S * (attempt + 1))


TRANSLATE_BATCH = 100  # sentences in one request
TRANSLATE_PROMPT = """Translate the subtitles of a travel video into natural, spoken {lang}.
The lines follow each other in one video: use the lines around a line to understand it. Speech
recognition wrote them, so fix an obviously misheard word. Keep names of people, places and
dishes, numbers and currencies. Keep each line about as long as the original and never join or
split lines. Return every line with its own "n".

"""
TRANSLATE_SCHEMA = {"type": "object", "required": ["lines"], "properties": {"lines": {
    "type": "array", "items": {"type": "object", "required": ["n", "text"], "properties": {
        "n": {"type": "integer"}, "text": {"type": "string"}}}}}}


def translated_captions(workspace, settings, lang="en"):
    """(.srt text of the whole video in `lang`, sentences left in the original language). Every
    sentence is translated once: the answers are kept in outputs/captions_<lang>.json."""
    from blocks import reels_maker
    path = Path(workspace) / "outputs" / f"captions_{lang}.json"
    try:
        known = json.loads(path.read_text(encoding="utf-8"))
        known = known if isinstance(known, dict) else {}
    except (OSError, ValueError):
        known = {}
    missing = []

    def translate(sentences):
        for again in (False, True):  # the second round asks for the lines the first answer left out
            todo = [s for s in dict.fromkeys(sentences) if s not in known]
            for i in range(0, len(todo), TRANSLATE_BATCH):
                part = todo[i:i + TRANSLATE_BATCH]
                try:
                    answer, _model = gemini_json(
                        settings, TRANSLATE_PROMPT.format(lang={"en": "English"}.get(lang, lang)) + json.dumps(
                            [{"n": n, "text": s} for n, s in enumerate(part, 1)], ensure_ascii=False), TRANSLATE_SCHEMA, 0.2)
                except Exception as e:
                    if not again:
                        raise
                    print(f"[publish_kit] {len(todo) - i} sentence(s) stay in the original language: {str(e)[:120]}")
                    break
                lines = answer.get("lines") if isinstance(answer, dict) else None
                lines = [x for x in lines if isinstance(x, dict) and type(x.get("n")) is int] if isinstance(lines, list) else []
                if any(x["n"] == 0 for x in lines):  # counted from 0: every line would get its neighbour's text
                    lines = []
                for x in lines:
                    text = " ".join(str(x.get("text") or "").split())
                    if text and 1 <= x["n"] <= len(part):
                        known[part[x["n"] - 1]] = text
                tmp = path.with_suffix(".tmp")  # after every request: a used-up quota loses nothing
                tmp.write_text(json.dumps(known, indent=1, ensure_ascii=False), encoding="utf-8")
                tmp.replace(path)
        missing.extend(s for s in sentences if s not in known)
        return [known.get(s, s) for s in sentences]

    return reels_maker.video_captions(workspace, settings, translate), len(missing)


def ai_failure_note(e, what):
    """Short, actionable status note for a failed Gemini call."""
    reason = str(e).splitlines()[0][:160] if str(e) else type(e).__name__
    hint = ("Add GEMINI_API_KEY in Settings and re-run." if "GEMINI_API_KEY" in reason
            else "The API key is set; try again in a minute.")
    return reason, f"AI {what} unavailable ({reason}). {hint}"


def load_inputs(workspace):
    """(plan, index, final_draft path) or raises FileNotFoundError with a clear message."""
    ws = Path(workspace)
    plan_path = ws / "edit_plan.json"
    if not plan_path.is_file():
        raise FileNotFoundError(f"{plan_path} not found - generate a draft first")
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    try:
        index = json.loads((ws / "media_index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        index = {"clips": {}}
    return plan, index, ws / "outputs" / "final_draft.mp4"


def sync_notes(timeline, final, duration):
    """Warnings when the rendered video (final_draft.mp4 / final_4k.mp4) does not match
    edit_plan.json."""
    notes = []
    if not timeline:
        return notes
    final = Path(final)
    plan_end = timeline[-1]["t1"]
    if duration is not None and abs(duration - plan_end) > 1.0:
        notes.append(f"{final.name} is {duration:.1f}s but edit_plan.json adds up to "
                     f"{plan_end:.1f}s - re-render so timestamps match exactly")
    plan_path = final.parent.parent / "edit_plan.json"
    if final.is_file() and plan_path.stat().st_mtime > final.stat().st_mtime + 1:
        notes.append(f"edit_plan.json is newer than {final.name} - re-render before "
                     "publishing")
    return notes


def final_is_old(outputs):
    """True when the draft was rendered after final_4k.mp4: the 4K then shows an earlier edit (the
    renderer leaves a video it does not have to change untouched)."""
    final4k, draft = Path(outputs) / "final_4k.mp4", Path(outputs) / "final_draft.mp4"
    return final4k.is_file() and draft.is_file() and draft.stat().st_mtime > final4k.stat().st_mtime + 1


def kit_video(workspace, timeline=None):
    """(video used for timestamps & thumbnails, notes). Prefers the crisp final_4k.mp4 when it
    matches the edit plan's length, else final_draft.mp4, else whichever exists."""
    out = Path(workspace) / "outputs"
    final4k, draft = out / "final_4k.mp4", out / "final_draft.mp4"
    plan_end = timeline[-1]["t1"] if timeline else None
    if final4k.is_file():
        d = ffprobe_duration(final4k)
        if d is None and draft.is_file():
            return draft, ["final_4k.mp4 could not be read (half-finished render, or ffprobe "
                           "missing) - used final_draft.mp4 instead"]
        if final_is_old(out):
            return draft, ["final_4k.mp4 is older than the last draft - used final_draft.mp4 instead"]
        if plan_end is None or (d and abs(d - plan_end) <= 1.0) or not draft.is_file():
            return final4k, []
        return draft, [f"final_4k.mp4 ({d:.1f}s) does not match edit_plan.json "
                       f"({plan_end:.1f}s) - used final_draft.mp4 instead"]
    return draft, []


# ---------------------------------------------------------------- chapters -----------------
def footage(timeline, a, b):
    """What [a, b) of the video shows: [[clip, second in the clip, second after a], ...]."""
    return [[e["clip_id"], round(e["src_start"] + max(a - e["t0"], 0), 2), round(max(e["t0"] - a, 0), 2)]
            for e in timeline if min(b, e["t1"]) - max(a, e["t0"]) > 0.2]


def same_footage(x, y):
    return len(x) == len(y) and all(
        p[0] == q[0] and abs(p[1] - q[1]) < 0.2 and abs(p[2] - q[2]) < 0.2 for p, q in zip(x, y))


def kit_is_old(workspace, settings, kit):
    """True when the chapter times of a stored kit do not fit the edit any more."""
    try:
        plan = json.loads((Path(workspace) / "edit_plan.json").read_text(encoding="utf-8"))
        now = youtube_chapters(build_timeline(plan, settings), (kit.get("video") or {}).get("duration_sec"),
                               kit.get("language") or "en")
        old_end, end = (kit.get("video") or {}).get("plan_duration_sec"), build_timeline(plan, settings)[-1]["t1"]
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        return False
    return bool(kit.get("generated_at")) and (
        abs((old_end or end) - end) > 1 or chapters_text(now) != (kit.get("chapters_text") or ""))


def youtube_chapters(timeline, duration=None, lang="en"):
    """[{start_sec, timestamp, title, chapter_ids}] - first at 00:00, each >= 10 s."""
    starts = []
    for sc in timeline:
        new = not starts or starts[-1]["chapter_ids"][-1] != sc["chapter_id"]
        if new or sc.get("heading"):  # the on-screen title of a scene names the part it opens
            title = new and sc["chapter_title"].strip() or f"Chapter {sc['chapter_id']}"
            if sc.get("heading") and re.fullmatch(r"Chapter \d+", title):
                title = sc["heading"]
            starts.append({"start_sec": sc["t0"], "title": title, "chapter_ids": [sc["chapter_id"]]})
    if not starts:
        return []
    starts[0]["start_sec"] = 0.0
    end = duration if duration else timeline[-1]["t1"]
    # whole-second starts (what YouTube parses), then merge chapters shorter than 10 s
    for c in starts:
        c["start_sec"] = float(math.floor(c["start_sec"]))
    merged = []
    for c in starts:
        if merged and c["start_sec"] - merged[-1]["start_sec"] < MIN_CHAPTER_S:
            merged[-1]["chapter_ids"] += c["chapter_ids"]  # previous too short: absorb
            if re.fullmatch(r"Chapter \d+", merged[-1]["title"]):
                merged[-1]["title"] = c["title"]
            continue
        merged.append(c)
    while len(merged) > 1 and end - merged[-1]["start_sec"] < MIN_CHAPTER_S:
        last = merged.pop()
        merged[-1]["chapter_ids"] += last["chapter_ids"]
    for c in merged:
        c["timestamp"] = fmt_ts(c["start_sec"])
        # the plan's placeholder title, in the language of the video
        c["title"] = re.sub(r"^Chapter (?=\d+$)", CHAPTER_WORD.get(lang, "Chapter") + " ", c["title"])
    return [{"start_sec": c["start_sec"], "timestamp": c["timestamp"], "title": c["title"],
             "chapter_ids": c["chapter_ids"]} for c in merged]


def chapters_text(chapters):
    return "\n".join(f"{c['timestamp']} {c['title']}" for c in chapters)


# ---------------------------------------------------------------- thumbnails ---------------
_HWACCEL = [sys.platform == "darwin"]


def _probe_gray(video, t):
    """Small grayscale frame at t as a float32 (PROBE_H, PROBE_W) array, or None."""
    import numpy as np
    buf = b""
    # VideoToolbox decode on macOS: same wall time, a fraction of the CPU (fanless laptops)
    for hw in ((["-hwaccel", "videotoolbox"], []) if _HWACCEL[0] else ([],)):
        r = subprocess.run(["ffmpeg", "-v", "error", *hw, "-ss", f"{max(0.0, t):.3f}",
                            "-i", str(video), "-frames:v", "1", "-vf",
                            f"scale={PROBE_W}:{PROBE_H},format=gray", "-f", "rawvideo", "-"],
                           capture_output=True)
        buf = r.stdout if r.returncode == 0 else b""
        if len(buf) >= PROBE_W * PROBE_H:
            break
        if hw:
            _HWACCEL[0] = False  # this machine/file cannot hw-decode: stop trying
    if len(buf) < PROBE_W * PROBE_H:
        return None
    return np.frombuffer(buf[:PROBE_W * PROBE_H], np.uint8).reshape(PROBE_H, PROBE_W) \
        .astype(np.float32)


def _frame_stats(a):
    """(sharpness = Laplacian variance, mean luma, contrast = std, clipped pixel fraction)."""
    lap = (4 * a[1:-1, 1:-1] - a[:-2, 1:-1] - a[2:, 1:-1] - a[1:-1, :-2] - a[1:-1, 2:])
    clipped = float(((a < 8) | (a > 248)).mean())
    return float(lap.var()), float(a.mean()), float(a.std()), clipped


def _light_factor(mean, std, clipped=0.0):
    """0..1: black/fade frames -> 0, well-lit mid-tones -> 1, blown-out / flat -> low."""
    if mean < 30 or std < 8 or clipped > 0.6:
        return 0.0
    f = min(1.0, (mean - 30) / 50)          # ramps to 1 at YAVG 80
    if mean > 200:
        f *= max(0.2, 1 - (mean - 200) / 55)
    if std < 25:
        f *= 0.5 + 0.5 * (std - 8) / 17     # low contrast = muddy thumbnail
    if clipped > CLIP_FRAC_MAX:             # large crushed / blown areas
        f *= max(0.2, 1 - (clipped - CLIP_FRAC_MAX) / 0.25)
    return f


def _thumb_candidates(timeline, key_clips):
    """[(t, scene_id, clip_id, kind, key, lo, hi)] mid-scene sample points with the safe
    window [lo, hi] around them (cut edges / cutaway borders excluded), bumpers excluded.
    key = 1.0 for the placed Key Shot scene, KEY_REUSE for other footage of a starred clip."""
    out = []
    for sc in timeline:
        if sc["role"] not in ("a_roll", "b_roll"):
            continue
        lo, hi = sc["t0"] + EDGE_S, sc["t1"] - EDGE_S
        if hi - lo < 1.0:
            continue
        key = 1.0 if sc.get("key_shot") else KEY_REUSE if sc["clip_id"] in key_clips else 0.0
        if sc["role"] == "b_roll":
            fr = (0.3, 0.5, 0.7) if key else (0.5,)
            out += [(lo + (hi - lo) * f, sc["scene_id"], sc["clip_id"], "b_roll", key, lo, hi)
                    for f in fr]
            continue
        # a_roll: sample the talking frame outside cutaway overlays (largest free gaps)
        gaps, cur = [], lo
        for o in sorted(sc["overlays"], key=lambda o: o["t0"]):
            if o["t0"] - 0.5 > cur:
                gaps.append((cur, o["t0"] - 0.5))
            cur = max(cur, o["t1"] + 0.5)
        if hi > cur:
            gaps.append((cur, hi))
        for a, b in sorted(gaps, key=lambda g: g[0] - g[1])[:2]:
            if b - a >= 1.0:
                out.append(((a + b) / 2, sc["scene_id"], sc["clip_id"], "a_roll", 0.0, a, b))
        for o in sc["overlays"]:
            if o["t1"] - o["t0"] >= 1.5:
                a, b = o["t0"] + 0.3, o["t1"] - 0.3   # stay off the cutaway's own cuts
                out.append(((o["t0"] + o["t1"]) / 2, sc["scene_id"], o["clip_id"], "cutaway",
                            KEY_REUSE if o["clip_id"] in key_clips else 0.0, a, b))
    return out


def _window_times(t, lo, hi):
    """3-4 sample times around t (+-1.5 s), clamped into the window, de-duplicated."""
    ts = sorted({round(min(hi, max(lo, t + o)), 2) for o in WINDOW_OFFSETS} | {round(t, 2)})
    keep = []
    for x in ts:  # drop near-duplicates created by clamping in short windows
        if not keep or x - keep[-1] >= 0.3:
            keep.append(x)
    return keep[:4] if len(keep) > 4 else keep


def _best_in_window(video, times):
    """Probe every time in a window and return the sharpest, best-exposed stable sample:
    (t, sharpness, mean, std, clipped) or None. A frame that differs strongly from all of
    its neighbours is a cut / flash / mid-dissolve and is skipped."""
    import numpy as np
    frames = [(t, _probe_gray(video, t)) for t in times]
    frames = [(t, a) for t, a in frames if a is not None]
    if not frames:
        return None
    best, best_q = None, -1.0
    for k, (t, a) in enumerate(frames):
        neigh = [frames[j][1] for j in (k - 1, k + 1) if 0 <= j < len(frames)]
        if len(frames) >= 3 and neigh and all(float(np.abs(a - n).mean()) > TRANSITION_DIFF
                                              for n in neigh):
            continue
        lap, mean, std, clipped = _frame_stats(a)
        q = math.log1p(lap) * _light_factor(mean, std, clipped)
        if q > best_q:
            best, best_q = (t, lap, mean, std, clipped), q
    return best


def pick_thumbnails(video, timeline, out_dir, key_clips, count=5):
    """Export the best `count` (4-5) frames as 16:9 JPGs; returns their metadata.
    Each candidate window is sampled at 3-4 nearby frames (+-1.5 s) and its sharpest,
    best-exposed, non-transition frame competes in the ranking."""
    count = min(5, max(4, int(count)))
    cands = _thumb_candidates(timeline, key_clips)
    with ThreadPoolExecutor(max_workers=4) as pool:
        stats = list(pool.map(lambda c: _best_in_window(video, _window_times(c[0], c[5], c[6])),
                              cands))
    scored = [(c, s) for c, s in zip(cands, stats) if s]
    if not scored:
        return []
    sharp = sorted(s[1] for _, s in scored)
    ref = sharp[len(sharp) // 2] or 1.0
    ranked = []
    for (_, sid, cid, kind, key, _, _), (t, lap, mean, std, clipped) in scored:
        sharp_n = min(1.0, math.log1p(lap / ref) / math.log1p(4.0))  # 1.0 at 4x the median
        quality = sharp_n * _light_factor(mean, std, clipped)
        if quality <= 0.05:
            continue
        ranked.append({"time_sec": round(t, 2), "timestamp": fmt_ts(t), "scene_id": sid,
                       "clip_id": cid, "kind": kind, "key_shot": key >= 1.0,
                       "sharpness": round(lap, 1), "brightness": round(mean, 1),
                       "score": round(100 * ((1 - KEY_BONUS) * quality + KEY_BONUS * key), 1)})
    ranked.sort(key=lambda r: -r["score"])
    picks = []
    per_kind = math.ceil(count / 2)  # mix faces (a_roll) and visuals (b_roll / cutaways)
    for strict, gap in ((True, THUMB_GAP_S), (False, THUMB_GAP_S / 2), (False, 3.0)):
        for r in ranked:  # relax spacing / variety rules only if too few frames qualify
            if len(picks) >= count:
                break
            if r in picks or any(abs(r["time_sec"] - p["time_sec"]) < gap
                                 or strict and r["scene_id"] == p["scene_id"] for p in picks):
                continue
            if strict and sum(p["kind"] == r["kind"] for p in picks) >= per_kind:
                continue
            picks.append(r)
    out_dir.mkdir(parents=True, exist_ok=True)
    # new frames under temporary names first: the old ones stay until a replacement exists
    made = []
    for p in sorted(picks, key=lambda r: -r["score"]):
        tmp = out_dir / f"new_thumb_{len(made) + 1:02d}.jpg"
        if _export_frame(video, p["time_sec"], tmp):
            made.append((tmp, p))
    if not made:
        return []
    archive = out_dir / "archive" / datetime.now().strftime("%Y%m%d-%H%M%S")
    for old in [*out_dir.glob("thumb_*.jpg"), *out_dir.glob("designed_thumb_*.jpg")]:
        archive.mkdir(parents=True, exist_ok=True)  # designs of the replaced frames too
        old.replace(archive / old.name)
    done = []
    for n, (tmp, p) in enumerate(made, 1):
        dst = out_dir / f"thumb_{n:02d}.jpg"
        tmp.replace(dst)
        done.append({"path": str(dst), "source": Path(video).name, **p})
    return done


def _export_frame(video, t, dst, size=THUMB_SIZE):
    """Accurately seeked full-quality frame at t, scaled + centre-cropped to 16:9 JPG."""
    from blocks.color import frame_filter
    w, h = size
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, t):.3f}",
                        "-i", str(video), "-frames:v", "1", "-vf",
                        frame_filter(video, f"scale={w}:{h}:force_original_aspect_ratio=increase:"
                                            f"flags=lanczos,crop={w}:{h},setsar=1"), "-q:v", "2", str(dst)],
                       capture_output=True)
    return r.returncode == 0 and Path(dst).is_file()


def _kit_path(workspace_dir):
    return Path(workspace_dir) / "outputs" / "publish_kit.json"


def thumb_name(entry):
    """File name of a kit entry. Kits store absolute paths that go stale when the project folder
    moves; the files themselves are always in outputs/thumbnails/."""
    return PureWindowsPath(str(entry.get("path") or entry.get("name") or "")).name  # splits / and \\


def _read_kit(workspace_dir):
    """publish_kit.json, a minimal kit if there is none."""
    try:
        return json.loads(_kit_path(workspace_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "partial", "thumbnails": [], "notes": []}


def _update_kit(workspace_dir, fn):
    """Read-modify-write publish_kit.json (atomic replace)."""
    path = _kit_path(workspace_dir)
    kit = _read_kit(workspace_dir)
    fn(kit)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(kit, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return kit


def capture_thumbnail_frame(workspace_dir, timestamp_sec, settings=None):
    """Grab an exact 16:9 1920x1080 frame at `timestamp_sec` (the moment the user paused on)
    from kit_video()'s choice (final_4k.mp4 only when it matches the plan) into outputs/thumbnails/capture_<ms>.jpg and
    append it to publish_kit.json["thumbnails"]. Returns {"ok", "path", "name", ...} or
    {"ok": False, "error"} - never raises for user-facing problems."""
    ws = Path(workspace_dir)
    out = ws / "outputs"
    src = next((p for p in (out / "final_4k.mp4", out / "final_draft.mp4") if p.is_file()), None)
    try:  # a final_4k.mp4 of an older edit would capture a different scene than the draft shows
        plan, _, _ = load_inputs(ws)
        src, _ = kit_video(ws, build_timeline(plan, settings or load_settings()))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if src is None or not src.is_file():
        return {"ok": False, "error": "neither final_4k.mp4 nor final_draft.mp4 found - render "
                                      "the video first"}
    if not shutil.which("ffmpeg"):
        return {"ok": False, "error": "FFmpeg not found on PATH"}
    try:
        t = float(timestamp_sec)
    except (TypeError, ValueError):
        return {"ok": False, "error": f"invalid timestamp: {timestamp_sec!r}"}
    dur = ffprobe_duration(src) or 0.0
    if not math.isfinite(t) or t < 0 or (dur and t > dur):
        return {"ok": False, "error": f"timestamp {t}s is outside the video (0-{dur:.1f}s)"}
    t = min(t, max(0.0, dur - 0.05)) if dur else t
    thumbs = out / "thumbnails"
    thumbs.mkdir(parents=True, exist_ok=True)
    dst = thumbs / f"capture_{int(round(t * 1000)):07d}.jpg"
    if not _export_frame(src, t, dst):
        return {"ok": False, "error": f"FFmpeg could not extract a frame at {t:.2f}s"}
    entry = {"path": str(dst), "time_sec": round(t, 3), "timestamp": fmt_ts(t),
             "kind": "custom", "source": src.name, "key_shot": False, "score": None}
    try:
        import numpy as np  # noqa: F401  (stats are informative only)
        a = _probe_gray(src, t)
        if a is not None:
            lap, mean, _, _ = _frame_stats(a)
            entry.update(sharpness=round(lap, 1), brightness=round(mean, 1))
    except ImportError:
        pass

    def add(kit):
        kit["thumbnails"] = [th for th in kit.get("thumbnails") or []
                             if thumb_name(th) != dst.name] + [entry]
    _update_kit(ws, add)
    print(f"[publish_kit] captured {dst.name} at {fmt_ts(t)} from {src.name}")
    return {"ok": True, "name": dst.name, **entry}


# ---------------------------------------------------------------- thumbnail designer -------
FONT_CANDIDATES = (
    # macOS
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Impact.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Black.ttf", "/Library/Fonts/Arial Bold.ttf",
    "/System/Library/Fonts/Supplemental/Verdana Bold.ttf",
    # Windows
    "C:/Windows/Fonts/ariblk.ttf", "C:/Windows/Fonts/impact.ttf",
    "C:/Windows/Fonts/seguibl.ttf", "C:/Windows/Fonts/arialbd.ttf",
    # Linux
    "/usr/share/fonts/truetype/noto/NotoSans-Black.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
)
ACCENT = (255, 214, 10)        # warm yellow second line
ACCENT_HI = (255, 212, 0)      # #FFD400 YouTube yellow punch line
AI_DESIGN_PROMPT = """Turn this video frame into a high-contrast, expressive 16:9 YouTube
thumbnail. Keep the real people, faces and the real place recognisable and authentic: do not
add, remove or replace people, do not change identities, no fake objects. Make it pop: punchy
contrast, vivid but natural colour, crisp detail, subtle dark vignette, emotion on faces
emphasised by light only. Add exactly this overlay text, large, bold, with a thick dark
outline / shadow so it reads on a phone, placed where it does not cover faces:
"{text}"
Spell it EXACTLY as given, character for character (keep {lang_name} letters such as İ ı Ş ş
Ğ ğ Ç ç Ö ö Ü ü). No other text, no logos, no watermarks, no emojis, no borders, no arrows."""


def _font_supports(font, text):
    """True when every non-ASCII glyph in `text` renders differently from .notdef."""
    try:
        missing = bytes(font.getmask("\U0010FFFD"))
        for ch in {c for c in text if ord(c) > 127 and not c.isspace()}:
            if bytes(font.getmask(ch)) == missing:
                return False
    except Exception:
        return False
    return True


def find_font(text="ĞÜŞİÖÇğüşıöç", preferred=None):
    """Path of a bold display font that covers `text` (Turkish-safe by default)."""
    from PIL import ImageFont
    for p in (preferred, *FONT_CANDIDATES):
        if not p or not Path(p).expanduser().is_file():
            continue
        try:
            f = ImageFont.truetype(str(Path(p).expanduser()), 48)
        except OSError:
            continue
        if _font_supports(f, text):
            return str(Path(p).expanduser())
    return None


def _display_upper(text, lang):
    """Locale-aware upper case (Turkish/Azeri dotted/dotless i)."""
    if lang in ("tr", "az"):
        text = text.replace("i", "İ").replace("ı", "I")
    return text.upper()


def _wrap_lines(words, max_lines=2):
    """Split words into 1-2 balanced lines (by character count)."""
    if len(words) <= 2 or max_lines == 1:
        return [" ".join(words)] if len(" ".join(words)) <= 14 or len(words) == 1 \
            else [" ".join(words[:len(words) // 2]), " ".join(words[len(words) // 2:])]
    best = None
    for k in range(1, len(words)):
        a, b = " ".join(words[:k]), " ".join(words[k:])
        cost = abs(len(a) - len(b))
        if best is None or cost < best[0]:
            best = (cost, [a, b])
    return best[1]


def _quiet_side(img):
    """'left' or 'right': the side with less fine detail (likely no faces / busy subject)."""
    import numpy as np
    g = np.asarray(img.convert("L").resize((192, 108)), np.float32)
    lap = np.abs(4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:])
    w = lap.shape[1]
    return "left" if lap[:, : w // 2].mean() <= lap[:, w // 2:].mean() else "right"


def _draw_line(d, ds, font, ln, x, y, fill, stroke, off):
    """One outlined + drop-shadowed text line (shadow goes to its own blurred layer)."""
    ds.text((x + off, y + off), ln, font=font, fill=(0, 0, 0, 230), stroke_width=stroke,
            stroke_fill=(0, 0, 0, 230))
    d.text((x, y), ln, font=font, fill=fill + (255,), stroke_width=stroke,
           stroke_fill=(8, 8, 8, 255))


def style_thumbnail_local(src_path, dst_path, overlay_text, lang="en", font_path=None):
    """Zero-token Pillow designer (YouTube look): decisive contrast/colour/sharpness boost,
    strong directional dark scrim on the calmer side, huge stacked display text with thick
    outline + deep shadow, the punch line in YouTube yellow on a dark ribbon.
    Returns (width, height, font used)."""
    from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
    import numpy as np
    W_, H_ = THUMB_SIZE
    img = ImageOps.fit(Image.open(src_path).convert("RGB"), THUMB_SIZE, Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=0.8)
    img = ImageEnhance.Contrast(img).enhance(1.25)
    img = ImageEnhance.Color(img).enhance(1.4)
    img = ImageEnhance.Brightness(img).enhance(1.04)
    img = ImageEnhance.Sharpness(img).enhance(1.8)

    text = " ".join(_display_upper(str(overlay_text or ""), lang).split())
    side = _quiet_side(img) if text else "left"
    yy, xx = np.mgrid[0:H_, 0:W_].astype(np.float32)
    r = np.sqrt(((xx - W_ / 2) / (W_ / 2)) ** 2 + ((yy - H_ / 2) / (H_ / 2)) ** 2)
    dark = np.clip((r - 0.6) / 0.8, 0, 1) * 0.5
    if text:
        lin = xx / W_ if side == "right" else 1 - xx / W_      # 1 at the text-side edge
        low = np.clip((yy / H_ - 0.25) / 0.75, 0, 1)             # stronger toward the bottom
        scrim = np.clip((lin - 0.2) / 0.55, 0, 1) ** 1.2 * (0.55 + 0.4 * low)
        dark = np.maximum(dark, np.clip(scrim, 0, 0.9))
    shade = Image.fromarray((255 * (1 - dark)).astype(np.uint8), "L")
    img = Image.composite(img, Image.new("RGB", THUMB_SIZE, (0, 0, 0)), shade)
    if not text:
        img.save(dst_path, "JPEG", quality=92, optimize=True)
        return W_, H_, None

    fpath = find_font(text + "ĞŞİ", font_path)
    words = text.split()
    lines = _wrap_lines(words) if len(words) > 1 else [text]
    if len(lines) == 1 and len(text) > 12 and len(words) > 1:
        lines = _wrap_lines(words)
    mk = lambda sz: (ImageFont.truetype(fpath, sz) if fpath else ImageFont.load_default(sz))
    max_w, max_h = W_ * 0.48, H_ * 0.46
    ref = "ĞÜŞİÖÇgy"
    size, font = 400, None
    while size >= 48:
        font = mk(size)
        widths = [font.getbbox(ln)[2] - font.getbbox(ln)[0] for ln in lines]
        lh = font.getbbox(ref)[3] - font.getbbox(ref)[1]
        if max(widths) + 2 * (size // 9) <= max_w and lh * len(lines) * 1.2 <= max_h:
            break
        size -= 6
    stroke = max(6, size // 9)
    off = max(8, size // 11)
    lh = font.getbbox(ref)[3] - font.getbbox(ref)[1]
    gap = int(lh * 0.2)
    block_h = lh * len(lines) + gap * (len(lines) - 1)
    margin_x, margin_y = int(W_ * 0.05), int(H_ * 0.09)
    y0 = H_ - margin_y - block_h
    ribbon = Image.new("RGBA", THUMB_SIZE, (0, 0, 0, 0))
    layer = Image.new("RGBA", THUMB_SIZE, (0, 0, 0, 0))
    shadow = Image.new("RGBA", THUMB_SIZE, (0, 0, 0, 0))
    dr, d, ds = ImageDraw.Draw(ribbon), ImageDraw.Draw(layer), ImageDraw.Draw(shadow)
    top = ref_top = font.getbbox(ref)[1]
    y = y0
    last = len(lines) - 1
    for k, ln in enumerate(lines):
        bx0, _, bx1, _ = font.getbbox(ln)
        x = margin_x - bx0 if side == "left" else W_ - margin_x - (bx1 - bx0) - bx0
        punch = k == last                      # punch line: yellow on a dark ribbon
        if punch:
            pad = size // 7
            dr.rounded_rectangle((x + bx0 - pad, y - pad, x + bx1 + pad, y + lh + pad),
                                 radius=pad, fill=(0, 0, 0, 175))
        _draw_line(d, ds, font, ln, x, y - top, ACCENT_HI if punch else (255, 255, 255),
                   stroke, off)
        y += lh + gap
    shadow = shadow.filter(ImageFilter.GaussianBlur(max(5, size // 16)))
    out = Image.alpha_composite(img.convert("RGBA"), ribbon)
    out = Image.alpha_composite(Image.alpha_composite(out, shadow), layer)
    out.convert("RGB").save(dst_path, "JPEG", quality=93, optimize=True)
    return W_, H_, Path(fpath).name if fpath else "PIL default"


def _short_reason(e):
    """One readable phrase for a Gemini error (UI-friendly fallback notes)."""
    m = str(e) or type(e).__name__
    if "GEMINI_API_KEY" in m:
        return "GEMINI_API_KEY missing"
    if re.search(r"\b429\b|RESOURCE_EXHAUSTED|quota", m, re.I):
        return "quota exhausted (429)"
    if re.search(r"\b(401|403)\b|API[_ ]key|PERMISSION_DENIED", m, re.I):
        return "API key rejected"
    if re.search(r"\b404\b|NOT_FOUND", m):
        return "model not available"
    if re.search(r"\b(500|503)\b|UNAVAILABLE", m):
        return "service busy"
    return m.splitlines()[0][:100]


def _ai_design(settings, cfg, src_path, dst_path, overlay_text, lang):
    """Gemini image editing: frame + overlay text -> designed 16:9 thumbnail. Returns the
    model used; raises on missing key / quota / API errors / no image returned."""
    from io import BytesIO
    from google.genai import types
    from PIL import Image, ImageOps
    from providers import get_provider
    provider = get_provider(settings, "gemini")   # raises without GEMINI_API_KEY
    frame = Image.open(src_path).convert("RGB")
    frame.thumbnail((1920, 1080))
    buf = BytesIO()
    frame.save(buf, "JPEG", quality=90)
    prompt = AI_DESIGN_PROMPT.format(text=" ".join(str(overlay_text).split()),
                                     lang_name=LANG_NAMES.get(lang, lang))
    parts = [types.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"), prompt]
    models = [m for m in dict.fromkeys([cfg.get("image_model"), *IMAGE_MODEL_FALLBACKS]) if m]
    errors = []
    for model in models:
        try:
            try:
                config = types.GenerateContentConfig(
                    response_modalities=["IMAGE"],
                    image_config=types.ImageConfig(aspect_ratio="16:9"))
            except (AttributeError, TypeError, ValueError):  # older SDK without ImageConfig
                config = types.GenerateContentConfig(response_modalities=["IMAGE", "TEXT"])
            resp = provider.client.models.generate_content(model=model, contents=parts,
                                                           config=config)
            for cand in resp.candidates or []:
                for part in (cand.content.parts if cand.content else None) or []:
                    data = getattr(part, "inline_data", None)
                    if data and data.data:
                        img = Image.open(BytesIO(data.data)).convert("RGB")
                        ImageOps.fit(img, THUMB_SIZE, Image.LANCZOS).save(
                            dst_path, "JPEG", quality=92, optimize=True)
                        return model
            errors.append(f"{model}: no image in response")
        except Exception as e:
            msg = _short_reason(e)
            errors.append(f"{model}: {msg}")
            if msg.startswith("API key"):
                break  # auth problems will not improve with another model
    raise RuntimeError("; ".join(errors) or "no image model available")


def _put_back(copy, design):
    try:
        os.replace(copy, design)
        if not any(copy.parent.iterdir()):
            copy.parent.rmdir()
    except OSError as e:  # (Windows: the picture is open somewhere) the copy stays in the archive
        print(f"[publish_kit] WARNING: {design.name} stays in {copy.parent}: {e}")


def design_thumbnail(workspace_dir, frame_filename, overlay_text, mode=None, settings=None):
    """Design a YouTube thumbnail from outputs/thumbnails/<frame_filename> ->
    outputs/thumbnails/designed_<stem>.jpg (1920x1080). mode: "ai_design" (Gemini image
    editing, auto-falls back to "local_styled" with a fallback_note), "local_styled" (Pillow,
    0 tokens) or "raw" (frame as-is); None = settings publish_kit.thumbnail_mode.
    Records the result in publish_kit.json["designed_thumbnails"]. Never raises for
    user-facing problems: returns {"ok": False, "error"} instead."""
    ws = Path(workspace_dir)
    settings = settings if settings is not None else load_settings()
    cfg = block_cfg(settings, "publish_kit", SETTINGS_SCHEMA)
    lang = primary_language(settings)
    thumbs = ws / "outputs" / "thumbnails"
    name = Path(str(frame_filename or "")).name           # no path traversal
    src = thumbs / name
    if not name or not src.is_file():
        return {"ok": False, "error": f"frame not found in outputs/thumbnails: {frame_filename}"}
    requested = mode or cfg["thumbnail_mode"]
    if requested not in THUMBNAIL_MODES:
        return {"ok": False, "error": f"unknown thumbnail mode '{requested}' "
                                      f"(use one of {', '.join(THUMBNAIL_MODES)})"}
    try:
        import PIL  # noqa: F401
    except ImportError:
        return {"ok": False, "error": "Pillow is not installed (pip install -r requirements.txt)"}
    text = " ".join(str(overlay_text or "").split())
    stem = Path(name).stem
    stem = stem[len("designed_"):] if stem.startswith("designed_") else stem
    dst = thumbs / f"designed_{stem}.jpg"
    used, model, note, font = requested, None, None, None
    paid = next((d["name"] for d in _read_kit(ws).get("designed_thumbnails") or []
                 if d.get("name") == dst.name and d.get("mode_used") == "ai_design" and dst.is_file()), None)
    keep = None
    try:
        if paid:  # an AI design costs money and never comes out the same again: kept before anything is written
            copy = thumbs / "archive" / datetime.now().strftime("%Y%m%d-%H%M%S") / paid
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dst, copy)
            keep = copy  # (only a whole copy may go back over the design)
        if requested == "ai_design":
            if not text:
                raise RuntimeError("no overlay text given")
            try:
                model = _ai_design(settings, cfg, src, dst, text, lang)
            except Exception as e:
                reason = str(e) if isinstance(e, RuntimeError) and ": " in str(e) \
                    else _short_reason(e)
                hint = ("Add GEMINI_API_KEY in Settings to enable AI design."
                        if "GEMINI_API_KEY" in reason else
                        "Image generation needs a Gemini plan with image quota - try again "
                        "later." if "quota" in reason else "Try again later.")
                note = f"AI design unavailable ({reason}). {hint} Used local styling instead."
                used = "local_styled"
                if dst.is_file():  # never overwrite the previous (paid) design with the fallback
                    dst = thumbs / f"designed_{stem}_local.jpg"
                print(f"[publish_kit] AI thumbnail design failed ({reason}); local fallback")
        if used == "local_styled":
            _, _, font = style_thumbnail_local(src, dst, text, lang,
                                               cfg.get("thumbnail_font") or None)
        elif used == "raw":
            from PIL import Image, ImageOps
            ImageOps.fit(Image.open(src).convert("RGB"), THUMB_SIZE, Image.LANCZOS) \
                .save(dst, "JPEG", quality=95)
    except Exception as e:
        if keep:
            _put_back(keep, thumbs / paid)
        return {"ok": False, "error": f"thumbnail design failed: {e}", "mode_requested": requested}
    from PIL import Image
    with Image.open(dst) as im:
        w, h = im.size
    if keep and paid != dst.name:  # not replaced: back in place, a write that broke off may have damaged it
        _put_back(keep, thumbs / paid)
    entry = {"path": str(dst), "name": dst.name, "source_frame": name, "overlay_text": text,
             "mode_requested": requested, "mode_used": used, "model": model, "font": font,
             "width": w, "height": h,
             "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if note:
        entry["fallback_note"] = note

    def add(kit):
        kit["designed_thumbnails"] = [d for d in kit.get("designed_thumbnails") or []
                                      if d.get("name") != dst.name] + [entry]
    _update_kit(ws, add)
    print(f"[publish_kit] designed {dst.name} ({used}{' via ' + model if model else ''}"
          f"{', font ' + font if font else ''})")
    return {"ok": True, "fallback_note": note, **entry}


# ---------------------------------------------------------------- metadata -----------------
def _speech_digest(speech, budget=TRANSCRIPT_BUDGET):
    """Kept speech grouped by chapter, evenly thinned to the character budget."""
    if not speech:
        return "(no usable speech)"
    total = sum(len(s["text"]) + 1 for s in speech)
    step = max(1, math.ceil(total / budget))
    lines, cur = [], None
    for k, s in enumerate(speech):
        if s["chapter_id"] != cur:
            cur = s["chapter_id"]
            lines.append(f"\n[chapter {cur} @ {fmt_ts(s['t0'])}]")
        if k % step == 0:
            lines.append(s["text"])
    return " ".join(lines).strip()


def _top_tags(timeline, n=12):
    c = Counter()
    for sc in timeline:
        if sc["role"] in ("a_roll", "b_roll"):
            w = sc["t1"] - sc["t0"]
            for tag in sc["tags"]:
                c[tag] += w
            for o in sc["overlays"]:
                for tag in o["tags"]:
                    c[tag] += o["t1"] - o["t0"]
    return [t for t, _ in c.most_common(n)]


def _clean_tags(tags, fallback, want):
    out, seen, size = [], set(), 0
    for t in list(tags) + list(fallback):
        t = re.sub(r"\s+", " ", re.sub("[_,]", " ", str(t)).lstrip("#")).strip().replace("İ", "i").lower()[:60]
        if not t or t in seen:
            continue
        if size + len(t) + 1 > TAGS_MAX_CHARS or len(out) >= want:
            break
        seen.add(t)
        out.append(t)
        size += len(t) + 1
    return out


def music_credits(workspace, timeline, settings):
    """One line for each song heard in the video: many free licences ask for it. A chapter's song
    (chosen as in renderer.py) plays over its B-roll, and under speech only if that is turned on."""
    from blocks import renderer
    try:
        plan = json.loads((Path(workspace) / "audio_plan.json").read_text(encoding="utf-8"))
        tracks = [s for s in plan.get("tracks") or [plan] if s.get("track") and Path(s["track"]).expanduser().is_file()]
    except (OSError, ValueError, AttributeError):
        return []
    audio = settings.get("audio") or {}
    if audio.get("broll_music_volume") == 0:
        return []
    under_speech = audio.get("music_during_speech") == "duck"
    heard = [c for c in dict.fromkeys(e["chapter_id"] for e in timeline) if under_speech or renderer._music_spans(
        [(e["t0"], e["t1"], e["muted"] and e["role"] == "b_roll") for e in timeline if e["chapter_id"] == c])[0]]
    songs = [tracks[(c - 1) % len(tracks)] for c in heard] if tracks else []
    lines = [str((s.get("attribution") or {}).get("credit") or PureWindowsPath(s.get("track") or "").stem) for s in songs]
    return list(dict.fromkeys(line.removeprefix("Music: ") for line in lines if line))


def _description(body, chapters, lang, credits=()):
    header = CHAPTERS_HEADER.get(lang, "Chapters")
    parts = [body.strip()] if body and body.strip() else []
    if chapters:
        parts.append(f"{header}:\n{chapters_text(chapters)}")
    if credits:
        parts.append("\n".join([f"{MUSIC_HEADER.get(lang, 'Music')}:", *credits]))
    return "\n\n".join(parts)


# ---------------------------------------------------------------- entry --------------------
def _fold(t):
    """Case-fold that also matches Turkish dotted/dotless I between upper and lower case."""
    return t.replace("İ", "i").replace("I", "ı").lower()


def _clean_thumb_texts(items, titles, limit=5):
    """2-4 word overlay texts (max 5 words tolerated), de-duplicated, never a full title.
    Texts that repeat a title's wording (>= 2 shared content words) are kept only as a last
    resort, after the ones that complement the titles."""
    words = lambda t: [w for w in re.sub(r"[^\w]+", " ", _fold(t)).split()]
    title_keys = {" ".join(words(t["title"])) for t in titles}
    title_words = [{w for w in words(t["title"]) if len(w) > 3} for t in titles]
    fresh, repeats, seen = [], [], set()
    for t in items or []:
        t = " ".join(str(t).replace("#", "").split()).strip(" .,;:-")
        k = " ".join(words(t))
        if not t or k in seen or k in title_keys or not 1 <= len(t.split()) <= 5:
            continue
        seen.add(k)
        content = {w for w in words(t) if len(w) > 3}
        overlap = max((len(content & tw) for tw in title_words), default=0)
        (repeats if overlap >= 2 else fresh).append(t)
    return (fresh + repeats)[:limit]


FIX_PROMPT = """Rewrite each numbered {lang_name} text below so it no longer contains any of
these banned phrases: {banned}. Change only the offending wording; keep meaning, length, tone,
line breaks and hashtags. Natural, spoken, friend-to-friend language. Return JSON "fixed": the
rewritten texts, same order and count.

{items}"""
FIX_SCHEMA = {"type": "object", "properties": {"fixed": {"type": "array",
              "items": {"type": "string"}}}, "required": ["fixed"]}


def _fix_banned(settings, bad, lang, titles, body, thumb_texts):
    """ONE tiny text-only Gemini call rewriting only the strings that contain a
    playbook-banned phrase (the model sometimes slips them in despite the prompt)."""
    has = lambda t: any(b in _fold(t) for b in bad)
    slots = [("t", k) for k, t in enumerate(titles) if has(t["title"])]
    slots += [("d", 0)] if body and has(body) else []
    slots += [("x", k) for k, t in enumerate(thumb_texts) if has(t)]
    if not slots:
        return titles, body, thumb_texts
    get = lambda kind, k: (titles[k]["title"] if kind == "t" else body if kind == "d"
                           else thumb_texts[k])
    try:
        data, _ = gemini_json(settings, FIX_PROMPT.format(
            lang_name=LANG_NAMES.get(lang, lang), banned=", ".join(f'"{b}"' for b in bad),
            items="\n\n".join(f"[{n}]\n{get(*sl)}" for n, sl in enumerate(slots, 1))),
            FIX_SCHEMA, temperature=0.4)
        fixed = [str(f).strip() for f in data.get("fixed") or []]
    except Exception as e:
        print(f"[publish_kit] banned-phrase rewrite failed ({str(e)[:80]})")
        return titles, body, thumb_texts
    if len(fixed) != len(slots):
        return titles, body, thumb_texts
    titles, thumb_texts = [dict(t) for t in titles], list(thumb_texts)
    for (kind, k), new in zip(slots, fixed):
        new = re.sub(r"^\[\d+\]\s*", "", new)
        if not new:
            continue
        if kind == "t":
            titles[k]["title"] = new[:100]
        elif kind == "d":
            body = new
        else:
            thumb_texts[k] = new
    print(f"[publish_kit] rewrote {len(slots)} text(s) containing banned phrases")
    return titles, body, thumb_texts


def _preserved_thumbs(out_dir, keep_auto=False):
    """Custom captures (and their designs) from the previous kit that still exist;
    keep_auto: also the auto-picked frames (when no new ones replaced them)."""
    try:
        old = json.loads((out_dir / "publish_kit.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], []
    here = lambda items: [{**d, "path": str(out_dir / "thumbnails" / thumb_name(d))} for d in items or []
                          if thumb_name(d) and (out_dir / "thumbnails" / thumb_name(d)).is_file()]
    caps = [t for t in here(old.get("thumbnails")) if keep_auto or t.get("kind") == "custom"]
    names = {thumb_name(t) for t in caps}
    designs = [d for d in here(old.get("designed_thumbnails")) if d.get("source_frame") in names]
    return caps, designs


def generate_publish_kit(workspace_dir, settings, channel_dna_path=None):
    """Build workspace/outputs/publish_kit.json (+ thumbnails). Never raises for missing
    API keys / API errors - the deterministic parts are always produced."""
    ws = Path(workspace_dir)
    settings = settings or {}
    cfg = block_cfg(settings, "publish_kit", SETTINGS_SCHEMA)
    lang = primary_language(settings)
    plan, index, _ = load_inputs(ws)
    out_dir = ws / "outputs"
    out_dir.mkdir(parents=True, exist_ok=True)
    notes = []
    if not shutil.which("ffprobe"):
        notes.append("ffprobe not found on PATH - video lengths could not be checked; install "
                     "FFmpeg with ffprobe")

    timeline = build_timeline(plan, settings)
    final, vnotes = kit_video(ws, timeline)
    notes += vnotes
    duration = ffprobe_duration(final) if final.is_file() else None
    notes += sync_notes(timeline, final, duration) + privacy_note(timeline)
    chapters = youtube_chapters(timeline, duration, lang)
    if len(chapters) < MIN_YT_CHAPTERS:
        notes.append(f"only {len(chapters)} chapter(s): YouTube needs >= {MIN_YT_CHAPTERS} "
                     f"timestamps to show chapters; an on-screen title on a scene starts one")

    # thumbnails (0 tokens)
    thumbs = []
    if not final.is_file():
        notes.append("neither final_4k.mp4 nor final_draft.mp4 found - render the video to "
                     "get thumbnails")
    elif not shutil.which("ffmpeg"):
        notes.append("FFmpeg not found on PATH - thumbnails skipped")
    else:
        key_clips = set()
        try:
            key_clips = set((json.loads((ws / "key_shots.json").read_text(encoding="utf-8"))
                             .get("key_shots") or {}).keys())
        except (OSError, ValueError, AttributeError):
            pass
        t0 = time.time()
        had_designs = any((out_dir / "thumbnails").glob("designed_thumb_*.jpg"))
        thumbs = pick_thumbnails(final, timeline, out_dir / "thumbnails", key_clips,
                                 cfg["thumbnail_count"])
        if thumbs and had_designs:
            notes.append("designed thumbnails of the previous frames were moved to "
                         "outputs/thumbnails/archive/")
        print(f"[publish_kit] {len(thumbs)} thumbnail candidate(s) from {final.name} in "
              f"{time.time() - t0:.0f}s -> {out_dir / 'thumbnails'}")
        if len(thumbs) < 4:
            notes.append(f"only {len(thumbs)} usable thumbnail frame(s) found")

    # metadata (ONE Gemini text call)
    want_tags = min(20, max(15, int(cfg["tag_count"])))
    top_tags = _top_tags(timeline)
    det_tags = (top_tags + [m.get("topic", "") for m in plan.get("topic_matches", [])]
                + _top_tags(timeline, 30))
    speech = timeline_speech(timeline, ws, index)
    dna, dna_src = load_channel_dna(settings, channel_dna_path)
    playbook, playbook_src = load_playbook(settings)
    if not playbook:
        notes.append("publishing_playbook.md not found - titles use built-in rules only")
    titles, thumb_texts, body, tags, model, status = [], [], "", [], None, "ok"
    try:
        prompt = METADATA_PROMPT.format(
            lang=lang, lang_name=LANG_NAMES.get(lang, lang), dna=dna or "(none)",
            playbook=playbook or "(none)",
            banned=", ".join(f'"{b}"' for b in banned_phrases(playbook)) or "(none)",
            chapters="\n".join(f"{n}. {c['timestamp']} {c['title']}"
                               for n, c in enumerate(chapters, 1)),
            tags=", ".join(top_tags), speech=_speech_digest(speech))
        data, model = gemini_json(settings, prompt, METADATA_SCHEMA, temperature=0.7)
        titles = [{"title": t["title"].strip()[:100], "en": t.get("en", "").strip()[:100]}
                  for t in data.get("titles", []) if t.get("title", "").strip()][:5]
        thumb_texts = _clean_thumb_texts(data.get("thumbnail_texts"), titles)
        body = data.get("description", "")
        tags = data.get("tags", [])
        polished = [" ".join(str(t).split())[:60] for t in data.get("chapter_titles") or []]
        if len(polished) == len(chapters) and all(polished):
            own = {sc["heading"] for sc in timeline if sc.get("heading")}  # written on the video by the user
            for c, t in zip(chapters, polished):
                if t != c["title"] and c["title"] not in own:
                    c["original_title"] = c["title"]
                    c["title"] = t
        elif chapters:
            notes.append("AI chapter titles did not match the chapter count - kept the "
                         "edit plan's titles")
        if len(titles) < 5:
            notes.append(f"Gemini returned {len(titles)} title(s) instead of 5")
        if len(thumb_texts) < 4:
            notes.append(f"only {len(thumb_texts)} usable thumbnail text idea(s)")
        bad = banned_phrases(playbook)
        titles, body, thumb_texts = _fix_banned(settings, bad, lang, titles, body, thumb_texts)
        texts = [("title", t["title"]) for t in titles] + [("description", body)] \
            + [("thumbnail text", t) for t in thumb_texts]
        flagged = sorted({f"{kind}: '{b}'" for kind, t in texts for b in bad if b in _fold(t)})
        if flagged:
            notes.append("playbook-banned phrase(s) slipped through, edit before publishing: "
                         + ", ".join(flagged))
        print(f"[publish_kit] metadata generated with {model}")
    except Exception as e:  # missing key, network, quota, bad JSON ...
        status = "fallback"
        reason, note = ai_failure_note(e, "metadata")
        notes.append(note + " Titles and thumbnail texts left empty; chapters, description "
                            "skeleton, deterministic tags and thumbnails are ready.")
        print(f"[publish_kit] AI metadata failed ({reason}); using deterministic fallback")
    tags = _clean_tags(tags, det_tags, want_tags)
    if len(tags) < 15:
        notes.append(f"only {len(tags)} tag(s) available (target 15-20)")
    print(f"[publish_kit] {len(chapters)} chapter(s): "
          + " | ".join(f"{c['timestamp']} {c['title']}" for c in chapters))
    # read late: keeps frames captured / designed while the kit was being built
    caps, designs = _preserved_thumbs(out_dir, keep_auto=not thumbs)

    kit = {
        "status": status,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "language": lang,
        "model": model,
        "channel_dna": dna_src,
        "playbook": playbook_src,
        "thumbnail_mode": cfg["thumbnail_mode"],
        "video": {"path": str(final), "duration_sec": round(duration, 3) if duration else None,
                  "plan_duration_sec": round(timeline[-1]["t1"], 3) if timeline else 0.0},
        "chapters": chapters,
        "chapters_text": chapters_text(chapters),
        "titles": titles,
        "thumbnail_texts": thumb_texts,
        "description": _description(body, chapters, lang, music_credits(ws, timeline, settings)),
        "tags": tags,
        "tags_csv": ", ".join(tags),
        "thumbnails": thumbs + caps,
        "designed_thumbnails": designs,
        "notes": notes,
    }
    dst = out_dir / "publish_kit.json"
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(kit, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(dst)
    print(f"[publish_kit] saved {dst} (status: {status})")
    for n in notes:
        print(f"[publish_kit] note: {n}")
    kit["path"] = str(dst)
    return kit


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="YouTube Publish Kit for final_draft.mp4")
    ap.add_argument("--workspace", default=str(ROOT / "workspace"))
    ap.add_argument("--settings", default=str(ROOT / "settings.json"))
    ap.add_argument("--channel-dna", default=None)
    ap.add_argument("--capture", type=float, metavar="SEC",
                    help="only grab a 16:9 frame at SEC from final_4k.mp4 (else final_draft)")
    ap.add_argument("--design", metavar="FRAME",
                    help="only design a thumbnail from outputs/thumbnails/FRAME")
    ap.add_argument("--text", default="", help="overlay text for --design")
    ap.add_argument("--mode", choices=THUMBNAIL_MODES, help="designer mode for --design "
                                                            "(default: settings)")
    a = ap.parse_args(argv)
    if a.capture is not None or a.design:
        settings = load_settings(a.settings)
        res = (capture_thumbnail_frame(a.workspace, a.capture, settings) if a.capture is not None
               else design_thumbnail(a.workspace, a.design, a.text, a.mode, settings))
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    try:
        kit = generate_publish_kit(a.workspace, load_settings(a.settings), a.channel_dna)
    except FileNotFoundError as e:
        print(f"[publish_kit] ERROR: {e}")
        return 1
    print(json.dumps({k: kit[k] for k in ("status", "titles", "thumbnail_texts", "tags",
                                          "chapters_text")}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
