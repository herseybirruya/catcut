"""Gemini provider (google-genai SDK). API key comes from .env (GEMINI_API_KEY)."""
import json
import os
import time
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

from .base_provider import QUALITY_FLAGS, SCENE_ROLES, BaseProvider

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gemini-2.5-flash"
INLINE_LIMIT = 15 * 1024 * 1024  # larger proxies go through the Files API

PRIVACY_TAGS = ("child_visible", "plate_visible")

PROMPT = (
    "You are tagging a video clip for a video editor's search index. Return JSON with: "
    "'tags': at most {n} concise lowercase English single-word or snake_case tags describing "
    "subjects, setting and mood (e.g. motorcycle, scenic, sunset, talking, crowd, party, road, "
    "cafe); 'visual_summary': ONE sentence in Turkish describing what is seen; "
    "'flags': only the quality problems that clearly apply, from {flags} "
    "(pocket_shot = camera accidentally recording inside a pocket/bag or covered lens). "
    "Use an empty list if none. Privacy: also include the tag 'child_visible' in 'tags' ONLY if "
    "a clearly identifiable child's face appears, and 'plate_visible' ONLY if a readable "
    "vehicle license plate appears (these two do not count toward the tag limit)."
)

PLAN_PROMPT = """You are a professional video editor. Plan a draft edit from the clip list below.
MODE: {mode}
CONSTRAINTS: {constraints}
CLIPS (recording order; dur in seconds; speech = [start, end, text]): {clips}

Rules:
- Group scenes into chapters at natural scene/topic boundaries. If single_chapter is true return
  exactly ONE chapter; otherwise aim for ~target_chapter_minutes per chapter
  (acceptable range: target-1 to target+2 minutes).
- Never cut mid-sentence: scenes containing speech start/end exactly on speech segment boundaries.
- Never use the same time range of a clip twice.
- If use_speech is true: build the story from clean, meaningful speech (role a_roll) and
  interleave short, topically relevant B-roll (role b_roll). Treat speech that looks like
  transcription noise (repetitions, gibberish, mixed languages, subtitle credits) as no speech.
- If use_speech is false: ignore speech; favor clips whose tags match preferred_tags, smooth flow.
- Avoid shaky/blurry clips unless needed; shaky/blurry b_roll max max_shaky_clip_seconds long.
- role "intro" only for a clip that clearly works as an opening/title, and only if
  has_external_intro is false.
- Use only given clip ids; 0 <= start < end <= dur.
- Write chapter titles and reasons in language "{language}"; reasons max 10 words."""

PLAN_SCHEMA = {
    "type": "object",
    "properties": {"chapters": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "scenes": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "clip_id": {"type": "string"},
                    "start": {"type": "number"},
                    "end": {"type": "number"},
                    "role": {"type": "string", "enum": SCENE_ROLES},
                    "reason": {"type": "string"},
                },
                "required": ["clip_id", "start", "end", "role", "reason"],
            }},
        },
        "required": ["title", "scenes"],
    }}},
    "required": ["chapters"],
}
MODE_KEYS = ("id", "title", "description", "pacing", "preferred_tags")


class GeminiProvider(BaseProvider):
    def __init__(self, model=None):
        load_dotenv(ROOT / ".env")
        key = os.getenv("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY missing (add it to .env)")
        self.client = genai.Client(api_key=key)
        self.model = model or DEFAULT_MODEL

    def _video_part(self, path):
        """Return (part, uploaded_file_or_None)."""
        path = Path(path)
        if path.stat().st_size <= INLINE_LIMIT:
            return types.Part.from_bytes(data=path.read_bytes(), mime_type="video/mp4"), None
        f = self.client.files.upload(file=str(path), config={"mime_type": "video/mp4"})
        while f.state and f.state.name == "PROCESSING":
            time.sleep(2)
            f = self.client.files.get(name=f.name)
        if f.state and f.state.name == "FAILED":
            raise RuntimeError("Gemini failed to process uploaded video")
        return f, f

    def analyze_clip(self, proxy_path, max_tags=8):
        part, uploaded = self._video_part(proxy_path)
        schema = {
            "type": "object",
            "properties": {
                "tags": {"type": "array", "items": {"type": "string"}},
                "visual_summary": {"type": "string"},
                "flags": {"type": "array", "items": {"type": "string", "enum": QUALITY_FLAGS}},
            },
            "required": ["tags", "visual_summary", "flags"],
        }
        cfg = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
            media_resolution=types.MediaResolution.MEDIA_RESOLUTION_LOW,  # fewer tokens
            temperature=0.2,
        )
        try:
            resp = self.client.models.generate_content(
                model=self.model,
                contents=[part, PROMPT.format(n=max_tags, flags=QUALITY_FLAGS)],
                config=cfg,
            )
        finally:
            if uploaded:
                try:
                    self.client.files.delete(name=uploaded.name)
                except Exception:
                    pass
        data = json.loads(resp.text)
        tags = [t.strip().lower().lstrip("#").replace(" ", "_") for t in data.get("tags", [])]
        tags = list(dict.fromkeys(t for t in tags if t))
        priv = [t for t in PRIVACY_TAGS if t in tags]
        tags = [t for t in tags if t not in PRIVACY_TAGS][:max_tags] + priv
        return {
            "tags": tags,
            "visual_summary": data.get("visual_summary", "").strip(),
            "flags": [f for f in data.get("flags", []) if f in QUALITY_FLAGS],
        }

    def generate_edit_plan(self, media_summary, mode_config, settings):
        compact = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
        mode = {k: mode_config[k] for k in MODE_KEYS if k in mode_config}
        prompt = PLAN_PROMPT.format(mode=compact(mode), constraints=compact(settings),
                                    clips=compact(media_summary),
                                    language=settings.get("language", "en"))
        resp = self.client.models.generate_content(
            model=self.model, contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json",
                                               response_schema=PLAN_SCHEMA, temperature=0.4),
        )
        return json.loads(resp.text)
