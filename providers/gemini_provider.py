"""Gemini provider (google-genai SDK). API key(s) come from .env: GEMINI_API_KEY and/or
GEMINI_API_KEYS (comma-separated); quota/rate-limited keys rotate automatically."""
import json
import os
import re
import threading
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


# --- Multi-key rotation -------------------------------------------------------------------
# Keys: GEMINI_API_KEYS="k1,k2,k3" and/or GEMINI_API_KEY="k1" (a comma list also works there).
# On a quota / rate-limit error the same request is retried with the next key; once every key
# is limited we back off briefly and try another round. Keys are NEVER logged, only "#i/n".
BACKOFF_ROUNDS = 3          # extra full rounds over all keys after everything is rate-limited
BACKOFF_BASE_S = 5          # round r waits BASE * 2**r seconds (or the server's retryDelay)
BACKOFF_MAX_S = 60
_RATE_RE = re.compile(r"\b429\b|RESOURCE_EXHAUSTED|quota|rate.?limit", re.I)
_HARD_RE = re.compile(r"PerDay|limit:\s*0\b", re.I)   # daily / zero quota: waiting won't help
_DELAY_RE = re.compile(r"retry(?:Delay|\s+in)['\"]?\s*[:=]?\s*['\"]?(\d+(?:\.\d+)?)\s*s", re.I)


def _load_keys():
    keys = []
    for var in ("GEMINI_API_KEYS", "GEMINI_API_KEY"):
        for k in re.split(r"[,;\s]+", os.getenv(var) or ""):
            k = k.strip().strip("'\"")
            if k and k not in keys:
                keys.append(k)
    return keys


def _is_rate_limit(e):
    return getattr(e, "code", None) == 429 or bool(_RATE_RE.search(str(e)))


class _RotatingModels:
    """Stands in for client.models so blocks calling provider.client.models.generate_content
    (publish_kit, meme_library) get key rotation for free."""

    def __init__(self, provider):
        self._p = provider

    def generate_content(self, *args, **kwargs):
        return self._p._with_rotation(lambda c: c.models.generate_content(*args, **kwargs),
                                      kwargs.get("model"))

    def __getattr__(self, name):
        return getattr(self._p._client_at(self._p._idx).models, name)


class _RotatingClient:
    def __init__(self, provider):
        self._p = provider
        self.models = _RotatingModels(provider)

    def __getattr__(self, name):   # files, etc. -> the currently active key's client
        return getattr(self._p._client_at(self._p._idx), name)


class GeminiProvider(BaseProvider):
    def __init__(self, model=None):
        load_dotenv(ROOT / ".env")
        self._keys = _load_keys()
        if not self._keys:
            raise RuntimeError("GEMINI_API_KEY missing (add it to .env)")
        self._clients = {}
        self._idx = 0
        self._hard = {}            # model -> key indices whose daily/zero quota is used up
        self._lock = threading.Lock()
        self.client = _RotatingClient(self)
        self.model = model or DEFAULT_MODEL

    def _client_at(self, i):
        with self._lock:
            if i not in self._clients:
                self._clients[i] = genai.Client(api_key=self._keys[i])
            return self._clients[i]

    def _scrub(self, text):
        for k in self._keys:
            text = text.replace(k, "***")
        return text

    def _with_rotation(self, fn, model=None):
        """Run fn(raw_client); on quota/rate-limit errors rotate keys, then back off."""
        n, model = len(self._keys), model or self.model
        hard = self._hard.setdefault(model, set())
        last = None
        for rnd in range(BACKOFF_ROUNDS + 1):
            soft_delay = None
            start = self._idx
            for step in range(n):
                i = (start + step) % n
                if i in hard:
                    continue
                if i != self._idx:
                    print(f"[gemini] Switching to API key #{i + 1}/{n}")
                    self._idx = i
                try:
                    return fn(self._client_at(i))
                except Exception as e:
                    if not _is_rate_limit(e):
                        raise
                    last, msg = e, str(e)
                    if _HARD_RE.search(msg):
                        hard.add(i)
                        print(f"[gemini] API key #{i + 1}/{n} quota exhausted for {model}")
                    else:
                        m = _DELAY_RE.search(msg)
                        d = float(m.group(1)) if m else 0.0
                        soft_delay = max(soft_delay or 0.0, d)
                        print(f"[gemini] API key #{i + 1}/{n} rate-limited")
            if len(hard) >= n or soft_delay is None or rnd >= BACKOFF_ROUNDS:
                break
            wait = min(BACKOFF_MAX_S, max(soft_delay, BACKOFF_BASE_S * 2 ** rnd))
            print(f"[gemini] All {n} API key(s) rate-limited; retrying in {wait:.0f}s "
                  f"(round {rnd + 1}/{BACKOFF_ROUNDS})")
            time.sleep(wait)
        detail = self._scrub(str(last).splitlines()[0][:200]) if last else "no usable key"
        raise RuntimeError(
            f"Gemini quota/rate limit reached on all {n} API key(s) for {model} (429 "
            f"RESOURCE_EXHAUSTED). Add more keys via GEMINI_API_KEYS in .env or try again "
            f"later. Last error: {detail}") from last

    def _video_part(self, path, client=None):
        """Return (part, uploaded_file_or_None)."""
        client = client or self._client_at(self._idx)
        path = Path(path)
        if path.stat().st_size <= INLINE_LIMIT:
            return types.Part.from_bytes(data=path.read_bytes(), mime_type="video/mp4"), None
        f = client.files.upload(file=str(path), config={"mime_type": "video/mp4"})
        while f.state and f.state.name == "PROCESSING":
            time.sleep(2)
            f = client.files.get(name=f.name)
        if f.state and f.state.name == "FAILED":
            raise RuntimeError("Gemini failed to process uploaded video")
        return f, f

    def analyze_clip(self, proxy_path, max_tags=8):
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

        def call(client):  # uploaded files belong to one key, so upload per attempt
            part, uploaded = self._video_part(proxy_path, client)
            try:
                return client.models.generate_content(
                    model=self.model,
                    contents=[part, PROMPT.format(n=max_tags, flags=QUALITY_FLAGS)],
                    config=cfg,
                )
            finally:
                if uploaded:
                    try:
                        client.files.delete(name=uploaded.name)
                    except Exception:
                        pass

        resp = self._with_rotation(call)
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
