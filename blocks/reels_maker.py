"""reels_maker: Instagram Reels / YouTube Shorts cut from the rendered long video.

Post-render tool, two stages:
1. `suggest_reels(workspace_dir, settings)` - ONE Gemini text call over the kept speech (exact
   final-video timestamps, scene tags) proposes 3 standalone 20-50 s vertical clips (strong
   hook, clear payoff, quotable moment). Every candidate is re-snapped deterministically to
   whole speech segments (never cuts mid-sentence), anchored on the AI's hook line, stripped of
   filler openers ("Aynen", "Evet", "Yani", "Ama", "Şey", "Hani", ...), clamped to 20-50 s, kept
   out of the intro/outro bumpers and de-overlapped. Framing is always full-screen 9:16 "crop"
   ("blur_fill" is an explicit opt-in only). Each candidate carries a 3-6 word `hook_banner`
   (instant topic context, e.g. "Full Moon Party Gerçeği"), 2-3 vibe tags (#komik, #kriz,
   #fiyat, ...) and its editable subtitle cues. No API key / API error -> deterministic scorer
   (speech density, reactions, topic words, hook/payoff shape). Saved to
   workspace/outputs/reels_candidates.json. Prompts include publishing_playbook.md (natural
   language, 3-channel hook). `hook_banner` is always populated; `fallback_hook_banner(c)` /
   `ensure_hook_banners(ws)` backfill older candidate files that lack it.
   Standalone music-only B-roll (b_roll / muted scenes, nobody speaking) is kept out of reels
   (setting skip_standalone_broll, default on): the prompt marks those scenes, and every
   candidate is post-processed - edges trimmed, windows with B-roll inside re-fitted into the
   B-roll-free stretch holding the hook, else kept with `broll_inside` for a UI warning.
   Speech-over-B-roll cutaways are untouched. Manual candidates (source "manual", added by the
   UI's In/Out marker), hand-edited ones and ones with a rendered reels/<id>.mp4 survive a
   re-suggest with their ids; new candidates take reel_NN ids that are still free. `clean_reel_window()` applies the same edge trim to
   manual ranges and at render time.
2. `render_reel(workspace_dir, start_sec, end_sec, output_name, framing, burn_subtitles,
   settings, quality, custom_cues, banner_text, banner_duration)` - two tiers:
     quality "preview": slices outputs/final_draft.mp4 (falls back to final_4k.mp4 when no
       draft exists) -> fast 360x640 check of framing and text, reels/<output_name>_preview.mp4.
     quality "final" (default): slices outputs/final_4k.mp4 (falls back to final_draft.mp4 with
       a note when no final render exists) -> 1080x1920 / 30 fps / H.264 + AAC
       (VideoToolbox when it works, else libx264) into reels/<output_name>.mp4.
   framing "crop" (default) = full-screen 9:16 centre crop; "blur_fill" = full 16:9 frame over
   a blurred, dimmed 9:16 copy of itself. Burned-in text, one UTF-8 .ass laid out at 1080x1920
   (libass scales it to the preview frame, so every margin stays proportional):
     - top hook banner (`banner_text`): bold white on a dark box, Alignment=8, MarginV
       ~200 px - visible for the WHOLE reel by default (banner_duration "full", so viewers who
       scroll in late still get the context) or 0.0-3.5 s with a fade ("intro");
     - bottom subtitles: `custom_cues` (user-edited [{start, end, text}] relative to the reel)
       when given, else the transcript mapped onto the reel timeline (via edit_plan.json
       scenes) as snappy 2-4 word bursts (`extract_reel_cues`), bold with a crisp dark outline
       + soft shadow, lifted ~400 px (at 1920p) clear of the Reels/Shorts UI (+ .srt sidecar).
   libass comes from PATH ffmpeg or a keg-only Homebrew `ffmpeg-full`; without it the reel
   renders without burned-in text and the result carries a clear warning (the .ass/.srt
   sidecars are still written).
"""
import difflib
import json
import math
import re
import shutil
import subprocess
import sys
import textwrap
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from blocks.publish_kit import (LANG_NAMES, _display_upper, ai_failure_note, block_cfg, build_timeline, ffprobe_duration, final_is_old, footage, same_footage,  # noqa: E402
                                fmt_ts, gemini_json, load_channel_dna, load_inputs,
                                load_playbook, load_settings, primary_language, sync_notes,
                                timed_words, timeline_speech)
from blocks.renderer import CAPTION_S, _h264_encoder  # noqa: E402  (shared cross-platform encoder probe)

# Read from settings["reels_maker"]; auto-rendered by the UI settings drawer.
SETTINGS_SCHEMA = {
    "reel_count": {"type": "choice", "options": [1, 2, 3, 4, 5], "default": 3,
                   "label": "Reel / Short candidates to suggest"},
    "min_sec": {"type": "number", "default": 20, "label": "Shortest reel (seconds)"},
    "max_sec": {"type": "number", "default": 50, "label": "Longest reel (seconds)"},
    "subtitle_font": {"type": "text", "default": "Arial",
                      "label": "Subtitle font (must include your language's characters)"},
    "subtitle_size": {"type": "number", "default": 92, "label": "Subtitle size (px at 1920p)"},
    "subtitle_margin_v": {"type": "number", "default": 400,
                          "label": "Subtitle distance from bottom (px, keeps clear of app UI)"},
    "banner_size": {"type": "number", "default": 76, "label": "Top hook banner size (px at 1920p)"},
    "banner_duration": {"type": "choice", "options": ["full", "intro"], "default": "full",
                        "label": "Top hook banner: whole reel (full) or intro only"},
    "banner_sec": {"type": "number", "default": 3.5,
                   "label": "Intro-only hook banner duration (seconds)"},
    "skip_standalone_broll": {"type": "bool", "default": True,
                              "label": "Keep standalone music-only B-roll out of reels "
                                       "(speech-over-B-roll cutaways stay)"},
}
BANNER_DURATIONS = ("full", "intro")
W, H, FPS = 1080, 1920, 30                # final tier
PREVIEW_W, PREVIEW_H = 360, 640           # preview tier (framing / subtitle check only)
QUALITIES = ("preview", "final")
DRAFT_VIDEO, FINAL_VIDEO = "final_draft.mp4", "final_4k.mp4"   # renderer.py outputs
FRAMINGS = ("crop", "blur_fill")
DEFAULT_FRAMING = "crop"                 # full-screen 9:16; blur_fill only on explicit request
BANNER_MARGIN_V = 200                    # top hook banner distance from the top (px at 1920p)
BANNER_WORDS = (3, 6)                    # hook banner length in words
# between two sentences; "3. günümüz" (third) is not one
SENTENCE_GAP = re.compile(r"(?<=[.!?…])(?<!\d\.)\s+|(?<=\d\.)\s+(?![a-zçğıöşü])")
CAPTION_LINE = 42                        # characters per line in the .srt of the whole video
CUE_WORDS = (2, 4)                       # bottom subtitle burst length in words
PAD_BEFORE_S, PAD_AFTER_S = 0.15, 0.4   # breathing room around the first/last sentence
HOOK_BACKOFF_S = 0.2                     # start this early when trimming fillers mid-line
TARGET_S = 35.0                          # deterministic windows aim for this length
MAX_OVERLAP = 0.3                        # candidates may share at most 30% of the shorter one
MAX_FILLER_SKIP = 3                      # filler-only opening lines skipped at most
HOOK_ANCHOR_S = (3.0, 10.0)              # AI hook line searched this far before/after start
VBITRATE, PREVIEW_VBITRATE = "12M", "1200k"
AAC = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
PREVIEW_AAC = ["-c:a", "aac", "-b:a", "96k", "-ar", "48000", "-ac", "2"]
EXPRESSIVE_RE = re.compile(r"(?<!\w)(ha(ha)+|he(he)+|a{3,}|oha+|vay|vay be|wow|omg|oh my|"
                           r"inanılmaz|harika|müthiş|amazing|crazy|çılgın|saçma|rezalet)(?!\w)|!",
                           re.I)
# continuation / filler openers a reel must never start on (lower-case, punctuation stripped)
FILLER_WORDS = {"aynen", "evet", "yani", "ama", "şey", "hani", "işte", "tamam", "peki", "ve",
                "çünkü", "zaten", "neyse", "valla", "vallahi", "hı", "hıhı", "ıı", "ee", "eee",
                "hmm", "ım", "so", "and", "but", "yeah", "yes", "okay", "ok", "anyway",
                "because", "um", "uh", "like", "well"}
FILLER_PHRASES = {("o", "yüzden"), ("bir", "de"), ("ondan", "sonra"), ("şöyle", "ki")}
FILLER_OPENER_EXAMPLES = ("Aynen", "Evet", "Yani", "Ama", "Şey", "Hani", "İşte", "Tamam",
                          "Yeah", "So", "And", "But")
VIBE_RULES = (  # deterministic vibe tags (AI tags are topped up with these)
    ("#komik", re.compile(r"(?<!\w)(ha(ha)+|he(he)+|komik|gül|şaka|espri|funny|lol)", re.I)),
    ("#kriz", re.compile(r"(rezalet|kriz|sorun|problem|illegal|kavga|sinir|berbat|felaket|"
                         r"dolandır|kazık|suratsız|fena|scam)", re.I)),
    ("#fiyat", re.compile(r"(\d+\s*(baht|lira|tl|dolar|euro|usd)|fiyat|kaç para|pahalı|ucuz|"
                          r"\bpara\b|price|expensive|cheap)", re.I)),
    ("#şok", re.compile(r"(inanılmaz|inanamad|oha|vay|şok|çılgın|wow|crazy)", re.I)),
    ("#tavsiye", re.compile(r"(tavsiye|öneri|sakın|mutlaka|ipucu|bilmeniz|tip\b|advice)", re.I)),
)
MAX_VIBE_TAGS = 3
BROLL_MIN_S = 0.3                        # standalone B-roll shorter than this is ignored
BROLL_EDGE_S = 1.5                       # B-roll this close to a reel edge counts as the edge
BROLL_RULE = """- B-ROLL RULE: scenes marked STANDALONE B-ROLL are music-only footage where nobody
  speaks. A clip must NOT start on, end on or contain one (viewers swipe away the moment the
  talking stops) - pick a range that lies between them. Speech OVER B-roll ("cutaway=") is fine
  and welcome: the story keeps going while the pictures move."""

SUGGEST_PROMPT = """You are a short-form video editor cutting Instagram Reels / YouTube Shorts
from a creator's finished long video. Respect the creator's voice (CHANNEL DNA) and follow the
PUBLISHING PLAYBOOK (natural spoken language, no clichés, 3-channel hook, correct place names -
the transcript is speech-to-text, fix misspelled names from context in titles and banners).

PRIMARY LANGUAGE: {lang_name} ({lang})
PUBLISHING PLAYBOOK:
{playbook}

CHANNEL DNA (summary):
{dna}

The long video is {duration:.0f}s. Usable range for clips: {lo:.1f}s - {hi:.1f}s (intro/outro
bumpers excluded). Below is every spoken line with its EXACT time in the final video
("start-end text"), grouped by scene with visual tags (cutaway = B-roll shown over the speaker).

{lines}

Pick {count} non-overlapping standalone clips of {mn}-{mx} seconds that work WITHOUT the rest of
the video, with a clear payoff/punchline before the end, ideally a quotable moment. Prefer funny
or honest couple banter, reactions, price shocks and useful insider tips.

HOOK RULES (most important - viewers swipe away within 1-2 seconds):
- start_sec MUST be the start of the punchiest line itself: a bold opinion, a shock, a laugh, a
  surprising number/price or a provocative question. The very first word must already grab.
- NEVER start on a filler / continuation / reply line, e.g. {fillers}. If the strong line
  follows such a word, start on the next line instead. Never start mid-thought.
- "hook" = that opening spoken line, copied verbatim from the transcript above.
- Never end mid-sentence: end_sec = the end of a spoken line.
{broll_rule}

HOOK BANNER ("hook_banner", REQUIRED, never empty): a short, punchy on-screen context title
that stays at the top of the whole reel so any scrolling viewer grasps the topic in half a
second. 3-6 words in {lang_name}, no hashtags, no emojis, no trailing punctuation, concrete
topic context (e.g. "Full Moon Party Gerçeği", "Tayland'da Motor Kiralama Tuzağı"). It must
complement the spoken hook, not repeat it word for word.

Return JSON "candidates": each with "title" (in {lang_name}, max 60 chars, conversational, no
clickbait),
"hook", "hook_banner", "reason" (one short sentence in {lang_name}), "score" (0-100, honest
virality estimate), "start_sec", "end_sec", and "vibe_tags": 2-3 short scannable hashtags
describing the vibe/topic (lower case, e.g. "#reels_worthy", "#komik", "#kriz", "#fiyat",
"#tavsiye")."""

SUGGEST_SCHEMA = {
    "type": "object",
    "properties": {"candidates": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "title": {"type": "string"}, "hook": {"type": "string"},
            "hook_banner": {"type": "string"},
            "reason": {"type": "string"}, "score": {"type": "number"},
            "start_sec": {"type": "number"}, "end_sec": {"type": "number"},
            "vibe_tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["title", "hook", "hook_banner", "reason", "score", "start_sec", "end_sec",
                     "vibe_tags"],
    }}},
    "required": ["candidates"],
}


# ---------------------------------------------------------------- shared -------------------
def _context(workspace, settings):
    plan, index, final = load_inputs(workspace)
    timeline = build_timeline(plan, settings)
    speech = [{**s, "lang": primary_language(settings)} for s in timeline_speech(timeline, workspace, index)]
    body = [sc for sc in timeline if sc["role"] not in ("intro", "outro")]
    lo = body[0]["t0"] if body else 0.0
    hi = body[-1]["t1"] if body else (timeline[-1]["t1"] if timeline else 0.0)
    return timeline, speech, final, lo, hi


def _overlap(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def _hook_banner(text, fallback=""):
    """3-6 word on-screen topic banner: hashtags / emojis / trailing punctuation stripped,
    capped at 6 words; too-short AI banners are topped up from `fallback` (the title)."""
    def words(t):
        t = re.sub(r"#\w+", "", str(t or ""))
        t = re.sub(r"[^\w\s'’&%+.,!?-]", "", t)
        return [w for w in t.split() if re.search(r"\w", w)]
    out = words(text)
    if len(out) < BANNER_WORDS[0]:
        out = words(fallback) or out
    kept = out[:BANNER_WORDS[1]]
    if len(out) > len(kept):  # shortened: end at the last comma or full stop, not inside a phrase
        ends = [i for i, w in enumerate(kept, 1) if w[-1] in ".,!?" and i >= BANNER_WORDS[0]
                and not re.fullmatch(r"\d+\.|[A-ZÇĞİÖŞÜ]\w{0,2}\.", w)]  # "3. gün", "St. George"
        kept = kept[:ends[-1]] if ends else kept
    return " ".join(kept).rstrip(".,;:!-— ")


def fallback_hook_banner(c):
    """3-6 word banner for a candidate dict (also for older reels_candidates.json
    entries without `hook_banner`): its own hook_banner -> title -> spoken hook (filler words
    stripped) -> first sentence of the transcript excerpt -> vibe tags.
    Empty for a manual cut without speech: its title is only a time range."""
    def first_sentence(t):  # filler openers ("Aynen. Evet ...") dropped before splitting
        t = str(t or "").strip()
        t = " ".join(t.split()[_filler_lead(t):])
        return SENTENCE_GAP.split(t)[0] if t else ""
    title = "" if re.match(r"\d+(:\d\d)+–", str(c.get("title") or "")) else c.get("title")
    sources = [c.get("hook_banner"), title, first_sentence(c.get("hook")),
               first_sentence(c.get("ai_hook")), first_sentence(c.get("transcript_excerpt"))]
    partial = ""
    for src in sources:
        b = _hook_banner(src)
        if len(b.split()) >= BANNER_WORDS[0]:
            return b
        partial = partial or b
    if partial:
        return partial
    tags = [t.lstrip("#").replace("_", " ").title() for t in c.get("vibe_tags") or []]
    return " ".join(tags[:3])


def ensure_hook_banners(workspace_dir):
    """Backfill an empty / missing `hook_banner` on every candidate in reels_candidates.json
    (older files) so the UI banner input is never empty. Returns the (possibly updated) data;
    the file is rewritten only when something changed."""
    path = _candidates_path(workspace_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = False
    for c in data.get("candidates", []):
        if not str(c.get("hook_banner") or "").strip():
            c["hook_banner"] = fallback_hook_banner(c)
            changed = True
    if changed:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    return data


# ---------------------------------------------------------------- hooks --------------------
def _norm_word(w):
    w = w.replace("İ", "i").replace("I", "ı").lower()
    return re.sub(r"[^\w]+", "", w)


def _filler_lead(text):
    """Number of filler / continuation words at the start of a line ("Aynen. Ama ne..." -> 2)."""
    words = [_norm_word(w) for w in text.split()]
    k = 0
    while k < len(words):
        if not words[k]:  # bare punctuation ("-", "...")
            k += 1
        elif k + 1 < len(words) and (words[k], words[k + 1]) in FILLER_PHRASES:
            k += 2
        elif words[k] in FILLER_WORDS:
            k += 1
        else:
            break
    return k


def starts_with_filler(text):
    return _filler_lead(text) > 0


def _filler_only(seg):
    """A line that is (almost) nothing but filler: "Aynen.", "Evet evet.", "Aynen öyle."."""
    words = seg["text"].split()
    return len(words) - _filler_lead(seg["text"]) < 2


def _strip_lead(seg):
    """Seconds into the line where its first real word starts (0 when it has no filler opener;
    char-proportional estimate, Whisper segments carry no word times) + the trimmed line."""
    words = seg["text"].split()
    k = _filler_lead(seg["text"])
    if not k or k >= len(words):
        return 0.0, seg
    before = len(" ".join(words[:k])) + 1
    frac = before / max(len(seg["text"].strip()), 1)
    off = max(0.0, (seg["t1"] - seg["t0"]) * frac - HOOK_BACKOFF_S)
    text = " ".join(words[k:])
    return off, {**seg, "t0": round(seg["t0"] + off, 3), "text": _display_upper(text[:1], seg.get("lang")) + text[1:]}


def _anchor_hook(hook, start, speech):
    """Start of the spoken line matching the AI's hook text near its start_sec, else start."""
    key = " ".join(_norm_word(w) for w in str(hook or "").split())
    if len(key) < 6:
        return start
    best, best_r = None, 0.0
    for s in speech:
        if not start - HOOK_ANCHOR_S[0] <= s["t0"] <= start + HOOK_ANCHOR_S[1]:
            continue
        line = " ".join(_norm_word(w) for w in s["text"].split())
        r = difflib.SequenceMatcher(None, key, line).ratio()
        if key in line or line in key:
            r = max(r, 0.9)
        if r > best_r:
            best, best_r = s, r
    return best["t0"] if best and best_r >= 0.6 else start


def _fit(start, end, speech, mn, mx, lo, hi):
    """Snap [start, end] to whole speech segments inside [lo, hi] and force mn..mx seconds.
    Never opens on a filler / continuation word: filler-only lines are skipped, filler words
    at the start of the first line are trimmed off. Returns (a, b, segments) or None."""
    segs = [s for s in speech if s["t0"] >= lo - 0.01 and s["t1"] <= hi + 0.01]
    if not segs:
        return None

    def nearest(t, edge):
        inside = [k for k, s in enumerate(segs) if s["t0"] <= t < s["t1"]]
        return inside[0] if inside else min(range(len(segs)), key=lambda k: abs(segs[k][edge] - t))

    i, j = nearest(start, "t0"), nearest(end - 0.01, "t1")
    for _ in range(MAX_FILLER_SKIP):  # "Aynen." / "Evet evet." openers: start on the next line
        if i + 1 < len(segs) and _filler_only(segs[i]):
            i += 1
    j = max(i, j)
    head = lambda i: segs[i]["t0"] + _strip_lead(segs[i])[0]
    span = lambda i, j: segs[j]["t1"] - head(i) + PAD_BEFORE_S + PAD_AFTER_S
    while span(i, j) < mn:
        if j + 1 < len(segs) and span(i, j + 1) <= mx:
            j += 1
        elif i > 0 and span(i - 1, j) <= mx and not _filler_only(segs[i - 1]):
            i -= 1
        else:
            break
    while span(i, j) > mx and j > i:
        j -= 1
    while span(i, j) > mx and i < j:
        i += 1
    # payoff: end on a finished sentence when one follows shortly (and still fits)
    for extra in range(1, 4):
        if segs[j]["text"].rstrip().endswith((".", "!", "?", "…")):
            break
        if j + extra < len(segs) and span(i, j + extra) <= mx \
                and segs[j + extra]["text"].rstrip().endswith((".", "!", "?", "…")):
            j += extra
            break
    off, first = _strip_lead(segs[i])
    if off > 0:  # filler words trimmed off the first line ("Ama ne yaptık" -> "Ne yaptık")
        a = max(lo, first["t0"])
    else:  # pad, but never back into the previous (skipped / filler) line
        prev_end = segs[i - 1]["t1"] if i > 0 and segs[i - 1]["t1"] <= segs[i]["t0"] else lo
        a = max(lo, prev_end, segs[i]["t0"] - PAD_BEFORE_S)
    b = min(hi, segs[j]["t1"] + PAD_AFTER_S)
    if b - a < mn:  # one long line / thin speech: let the picture run on after it
        b = min(hi, a + mn)
    if b - a < mn - 0.5 or b - a > mx + 0.5:
        return None
    return round(a, 2), round(b, 2), [first, *segs[i + 1:j + 1]]


def _excerpt(segs, limit=320):
    text = " ".join(s["text"] for s in segs)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


def _topic_words(settings):
    kw = settings.get("ai_director", {}).get("topic_keywords") or {}
    return [w.lower() for words in kw.values() for w in words if len(w) > 2]


def _heuristic_score(segs, dur, topics):
    text = " ".join(s["text"] for s in segs)
    low = text.lower()
    words = len(text.split())
    density = min(1.0, words / max(dur, 1) / 3.0)
    expressive = min(1.0, len(EXPRESSIVE_RE.findall(text)) / 3)
    topic = min(1.0, sum(low.count(w) for w in topics) / 2)
    first, last = segs[0]["text"].strip(), segs[-1]["text"].strip()
    hook = 0.0 if starts_with_filler(first) else 0.5
    if first.endswith(("?", "!")) or EXPRESSIVE_RE.search(first):
        hook += 0.5
    payoff = 1.0 if last.endswith((".", "!", "?")) else 0.3
    return round(100 * (0.35 * density + 0.25 * expressive + 0.15 * topic + 0.15 * hook
                        + 0.10 * payoff))


def _deterministic(speech, timeline, cfg, lo, hi, topics):
    """All speech-aligned windows, best first (0 tokens)."""
    out = []
    segs = [s for s in speech if s["t0"] >= lo and s["t1"] <= hi]
    for k, s in enumerate(segs):
        if starts_with_filler(s["text"]):
            continue
        target_end = s["t0"] + min(TARGET_S, cfg["max_sec"])
        fit = _fit(s["t0"], target_end, speech, cfg["min_sec"], cfg["max_sec"], lo, hi)
        if not fit:
            continue
        a, b, win = fit
        score = _heuristic_score(win, b - a, topics)
        lines = [x["text"].strip() for x in win]
        first = lines[0]
        title = next((x for x in lines if len(x.split()) >= 4), first)
        out.append({"title": " ".join(title.split()[:8]).rstrip(",;:"), "hook": first,
                    "reason": "Deterministic pick: dense speech, reactions/topic words, "
                              "clean sentence start and ending.",
                    "score": score, "start_sec": a, "end_sec": b, "segs": win, "source": "fallback"})
    out.sort(key=lambda c: -c["score"])
    return out


def _scenery(timeline, cfg, lo, hi, lang):
    """Windows of whole scenes for a video nobody speaks in, best first (0 tokens)."""
    out, body = [], [sc for sc in timeline if sc["t0"] >= lo and sc["t1"] <= hi]
    least = min(cfg["min_sec"], hi - lo)  # a short video is one Reel
    for k, first in enumerate(body):
        win = []
        for sc in body[k:]:
            win.append(sc)
            if sc["t1"] - first["t0"] >= least - 0.01:
                break
        else:
            continue
        a, b = first["t0"], min(win[-1]["t1"], first["t0"] + cfg["max_sec"])
        tags = [t for t, _ in Counter(t for sc in win for t in sc.get("tags") or []).most_common()]
        named = [sc.get("chapter_title") or "" for sc in win]  # the AI's name of the chapter, not "Chapter 1"
        title = next((sc["caption"] for sc in win if sc.get("caption")), "") or next(
            (n for n in named if n and not re.fullmatch(r"\w+ \d+", n)), "") or ", ".join(
            t.replace("_", " ") for t in tags[:3]).capitalize() or ("Manzara" if lang == "tr" else "Scenery")
        out.append({"title": title, "hook": "", "reason": "Scenery: whole scenes, starred and varied shots first.",
                    "vibe_tags": tags[:MAX_VIBE_TAGS], "start_sec": round(a, 2), "end_sec": round(b, 2),
                    "score": min(90, 40 + 15 * sum(bool(sc.get("key_shot")) for sc in win) + 4 * len(tags)),
                    "segs": [{"text": "", "scene_id": sc["scene_id"], "t0": sc["t0"], "t1": sc["t1"]} for sc in win],
                    "source": "fallback"})
    out.sort(key=lambda c: -c["score"])
    return out


def _clean_tag(t):
    t = re.sub(r"[^\w]+", "_", str(t).replace("İ", "i").lower().lstrip("#")).strip("_")
    return f"#{t}" if t else None


def _vibe_tags(ai_tags, segs, score, settings):
    """2-3 scannable tags: the AI's first, topped up deterministically (reactions, crisis,
    prices, topic keywords, #reels_worthy for strong scores)."""
    out = []
    add = lambda t: t and t not in out and len(out) < MAX_VIBE_TAGS and out.append(t)
    for t in ai_tags or []:
        add(_clean_tag(t))
    text = " ".join(s["text"] for s in segs)
    if score >= 70:
        add("#reels_worthy")
    for tag, rx in VIBE_RULES:
        if rx.search(text):
            add(tag)
    low = text.lower()
    for topic, words in (settings.get("ai_director", {}).get("topic_keywords") or {}).items():
        if any(len(w) > 2 and w.lower() in low for w in words):
            add(_clean_tag(topic))
    if len(out) < 2:
        add("#reels_worthy" if score >= 50 else "#vlog")
    return out


def _dedupe(cands, count):
    keep = []
    for c in cands:
        if any(_overlap(c["start_sec"], c["end_sec"], k["start_sec"], k["end_sec"])
               > MAX_OVERLAP * min(c["end_sec"] - c["start_sec"], k["end_sec"] - k["start_sec"])
               for k in keep):
            continue
        keep.append(c)
        if len(keep) >= count:
            break
    return keep


def _lines_for_llm(timeline, speech, lo, hi, mark_broll=False):
    by_scene = {}
    for s in speech:
        if s["t0"] >= lo and s["t1"] <= hi:
            by_scene.setdefault(s["scene_id"], []).append(s)
    out = []
    for sc in timeline:
        rows = by_scene.get(sc["scene_id"])
        if mark_broll and not rows and _is_standalone_broll(sc) and lo <= sc["t0"] < hi:
            out.append(f"# {sc['scene_id']} [{sc['t0']:.1f}-{sc['t1']:.1f}] STANDALONE B-ROLL "
                       f"(music only, no speech) tags={','.join(sc['tags'][:6])}")
            continue
        if not rows:
            continue
        cut = sorted({t for o in sc["overlays"] for t in o["tags"]})[:6]
        out.append(f"# {sc['scene_id']} [{sc['t0']:.1f}-{sc['t1']:.1f}] tags="
                   f"{','.join(sc['tags'][:6])}" + (f" cutaway={','.join(cut)}" if cut else ""))
        out += [f"{r['t0']:.1f}-{r['t1']:.1f} {r['text']}" for r in rows]
    return "\n".join(out)


# ---------------------------------------------------------------- standalone b-roll --------
def _is_standalone_broll(sc):
    """A body scene nobody speaks in: a b_roll scene (music bed) or a muted a_roll. Speech over
    B-roll (cutaway overlays on an a_roll scene) never counts - those keep viewers watching."""
    if sc.get("role") in ("intro", "outro", "meme"):  # a meme cutaway has its own audio
        return False
    return sc.get("role") != "a_roll" or bool(sc.get("muted"))


def broll_spans(timeline, a, b):
    """Merged [(t0, t1, [scene_ids])] standalone B-roll stretches overlapping [a, b] by at least
    BROLL_MIN_S, clipped to [a, b]. None in a video that is scenery from start to end."""
    if all(_is_standalone_broll(sc) for sc in timeline if sc["role"] not in ("intro", "outro", "meme")):
        return []
    spans = []
    for sc in timeline:
        if not _is_standalone_broll(sc) or _overlap(sc["t0"], sc["t1"], a, b) < BROLL_MIN_S:
            continue
        s0, s1 = max(a, sc["t0"]), min(b, sc["t1"])
        if spans and s0 - spans[-1][1] <= 0.05:
            spans[-1] = (spans[-1][0], s1, spans[-1][2] + [sc["scene_id"]])
        else:
            spans.append((s0, s1, [sc["scene_id"]]))
    return spans


def _trim_broll_edges(a, b, timeline, eps=None):
    """Move `a` past leading and `b` before trailing standalone B-roll (a span starting within
    BROLL_EDGE_S of an edge counts as leading / trailing - a speech tail that short before the
    music is no hook). Returns (a, b, spans still inside the window)."""
    eps = BROLL_EDGE_S if eps is None else eps
    while b > a:
        spans = broll_spans(timeline, a, b)
        if not spans:
            return a, b, []
        if spans[0][0] <= a + eps:
            a = spans[0][1]
        elif spans[-1][1] >= b - eps:
            b = spans[-1][0]
        else:
            return a, b, spans
    return a, b, []


def _free_region(timeline, t, lo, hi):
    """Largest stretch around `t` inside [lo, hi] without standalone B-roll."""
    for sc in timeline:
        if not _is_standalone_broll(sc) or sc["t1"] - sc["t0"] < BROLL_MIN_S:
            continue
        if sc["t1"] <= t:
            lo = max(lo, sc["t1"])
        elif sc["t0"] >= t:
            hi = min(hi, sc["t0"])
    return lo, hi


def _span_list(spans):
    return [[round(s0, 2), round(s1, 2)] for s0, s1, _ in spans]


def _avoid_broll(c, timeline, speech, cfg, lo, hi):
    """Suggestion post-processing: a reel never opens / ends on standalone music-only B-roll
    and, when possible, contains none. Edges are trimmed; a window with B-roll inside is
    re-fitted (whole sentences, min..max length) into the B-roll-free stretch holding its hook,
    else the longest other stretch. When nothing fits, the (edge-trimmed) window is kept and
    carries `broll_inside` [[t0, t1], ...] so the UI can warn."""
    a0, b0 = c["start_sec"], c["end_sec"]
    if not broll_spans(timeline, a0, b0):
        return c
    mn, mx = cfg["min_sec"], cfg["max_sec"]
    a, b, mid = _trim_broll_edges(a0, b0, timeline)
    keep = lambda x, y: [s for s in c["segs"] if s["t1"] > x + 0.01 and s["t0"] < y - 0.01]
    if not mid and b - a >= mn - 0.5 and keep(a, b):
        return {**c, "start_sec": round(a, 2), "end_sec": round(b, 2), "segs": keep(a, b),
                "broll_trimmed": True}
    cuts = [a] + [x for s in mid for x in s[:2]] + [b]
    pieces = [(cuts[k], cuts[k + 1]) for k in range(0, len(cuts) - 1, 2)
              if cuts[k + 1] - cuts[k] > 0.5]
    for p0, p1 in pieces[:1] + sorted(pieces[1:], key=lambda p: p[0] - p[1]):
        r0, r1 = _free_region(timeline, (p0 + p1) / 2, lo, hi)
        fit = _fit(p0, max(p1, p0 + mn), speech, mn, mx, r0, r1)
        if fit and not broll_spans(timeline, fit[0], fit[1]):
            return {**c, "start_sec": fit[0], "end_sec": fit[1], "segs": fit[2],
                    "broll_trimmed": True}
    if b - a >= 3.0 and keep(a, b):  # cannot avoid it: at least drop the edges
        c = {**c, "start_sec": round(a, 2), "end_sec": round(b, 2), "segs": keep(a, b)}
    return {**c, "broll_inside": _span_list(broll_spans(timeline, c["start_sec"],
                                                        c["end_sec"]))}


def clean_reel_window(workspace_dir, start_sec, end_sec, settings=None, min_sec=3.0,
                      timeline=None):
    """Manual / render-time reel range check against standalone music-only B-roll.
    With settings reels_maker.skip_standalone_broll on (default), leading / trailing B-roll is
    trimmed off as long as `min_sec` remain (mid-window B-roll is never spliced out - it is
    reported in `broll_inside` so the caller can warn). Returns {"start_sec", "end_sec",
    "trimmed_lead", "trimmed_tail", "broll_inside": [[t0, t1], ...], "enabled", "timeline"}."""
    settings = settings if settings is not None else load_settings()
    cfg = block_cfg(settings, "reels_maker", SETTINGS_SCHEMA)
    a, b = float(start_sec), float(end_sec)
    out = {"start_sec": round(a, 3), "end_sec": round(b, 3), "trimmed_lead": 0.0,
           "trimmed_tail": 0.0, "broll_inside": [],
           "enabled": bool(cfg.get("skip_standalone_broll", True))}
    if timeline is None:
        try:
            plan, _, _ = load_inputs(Path(workspace_dir))
            timeline = build_timeline(plan, settings)
        except Exception:  # no / unreadable plan: nothing to check against
            timeline = []
    out["timeline"] = timeline
    if not timeline:
        return out
    if out["enabled"]:
        ta, tb, _ = _trim_broll_edges(a, b, timeline)
        if tb - ta >= min_sec and (ta, tb) != (a, b):
            out.update(start_sec=round(ta, 3), end_sec=round(tb, 3),
                       trimmed_lead=round(ta - a, 2), trimmed_tail=round(b - tb, 2))
            a, b = ta, tb
    out["broll_inside"] = _span_list(broll_spans(timeline, a, b))
    return out


# ---------------------------------------------------------------- stage 1 ------------------
def suggest_reels(workspace_dir, settings):
    """Propose reel candidates -> workspace/outputs/reels_candidates.json (returns the dict)."""
    ws = Path(workspace_dir)
    settings = settings or {}
    cfg = block_cfg(settings, "reels_maker", SETTINGS_SCHEMA)
    cfg["min_sec"], cfg["max_sec"] = float(cfg["min_sec"]), float(cfg["max_sec"])
    count = max(1, int(cfg["reel_count"]))
    lang = primary_language(settings)
    timeline, speech, final, lo, hi = _context(ws, settings)
    duration = ffprobe_duration(final) if final.is_file() else None
    notes = sync_notes(timeline, final, duration)
    if not final.is_file():
        notes.append("final_draft.mp4 not found - render the draft before rendering reels")
    if not shutil.which("ffprobe"):
        notes.append("ffprobe not found on PATH - video length could not be checked; install "
                     "FFmpeg with ffprobe")
    topics = _topic_words(settings)
    skip_broll = bool(cfg.get("skip_standalone_broll", True))
    fallback = _deterministic(speech, timeline, cfg, lo, hi, topics) if speech else _scenery(timeline, cfg, lo, hi, lang)
    if skip_broll:  # deterministic windows obey the same no-standalone-B-roll rule
        fallback = [_avoid_broll(c, timeline, speech, cfg, lo, hi) for c in fallback]
        fallback.sort(key=lambda c: (bool(c.get("broll_inside")), -c["score"]))

    picked, model, status = [], None, "ok"
    try:
        if not speech:
            raise RuntimeError("no kept speech in edit_plan.json")
        dna, _ = load_channel_dna(settings)
        playbook, _ = load_playbook(settings)
        prompt = SUGGEST_PROMPT.format(
            lang=lang, lang_name=LANG_NAMES.get(lang, lang), dna=dna[:2000] or "(none)",
            playbook=playbook or "(none)",
            duration=duration or (timeline[-1]["t1"] if timeline else 0), lo=lo, hi=hi,
            lines=_lines_for_llm(timeline, speech, lo, hi, mark_broll=skip_broll), count=count,
            mn=int(cfg["min_sec"]), mx=int(cfg["max_sec"]),
            fillers=", ".join(f'"{w}"' for w in FILLER_OPENER_EXAMPLES),
            broll_rule=BROLL_RULE if skip_broll else "")
        data, model = gemini_json(settings, prompt, SUGGEST_SCHEMA, temperature=0.5)
        for c in data.get("candidates", []):
            try:
                ai_a, ai_b = float(c["start_sec"]), float(c["end_sec"])
                # start ON the hook line the AI quoted (keeping the AI's end point)
                a0 = _anchor_hook(c.get("hook"), ai_a, speech)
                fit = _fit(a0, max(ai_b, a0 + cfg["min_sec"]), speech,
                           cfg["min_sec"], cfg["max_sec"], lo, hi)
            except (KeyError, TypeError, ValueError):
                fit = None
            if not fit:
                notes.append(f"AI candidate '{c.get('title', '?')}' had an unusable range, "
                             f"skipped")
                continue
            a, b, win = fit
            row = {**{k: c.get(k) for k in ("title", "hook", "hook_banner", "reason",
                                             "vibe_tags")},
                   "score": int(max(0, min(100, float(c.get("score") or 0)))),
                   "start_sec": a, "end_sec": b, "segs": win, "source": "ai",
                   "ai_range": [c.get("start_sec"), c.get("end_sec")]}
            if skip_broll:
                row = _avoid_broll(row, timeline, speech, cfg, lo, hi)
                if row.get("broll_trimmed"):
                    notes.append(f"AI candidate '{row.get('title') or '?'}' re-cut to keep "
                                 f"standalone music-only B-roll out")
            picked.append(row)
        print(f"[reels_maker] {len(picked)} AI candidate(s) from {model}")
    except Exception as e:
        if speech:
            status = "fallback"
            reason, note = ai_failure_note(e, "suggestions")
            notes.append(note + " Deterministic candidates used.")
            print(f"[reels_maker] AI suggestions failed ({reason}); deterministic fallback")
        else:
            notes.append("no speech in this video: the Reels come from the scenery")

    dst = ws / "outputs" / "reels_candidates.json"
    reels_dir = dst.parent / "reels"
    kept = []  # manual, hand-edited (UI saves mark cues_edited) or already rendered reels
    try:
        old = json.loads(dst.read_text(encoding="utf-8"))
        for c in old.get("candidates", []):
            if c.get("source") == "manual" or c.get("cues_edited") or "framing" in c \
                    or (reels_dir / f"{c.get('id')}.mp4").is_file():
                c.setdefault("created_at", old.get("generated_at"))  # keeps its render visible
                kept.append(c)
    except (OSError, ValueError, AttributeError):
        if dst.is_file():  # unreadable old list: keep a copy instead of silently replacing it
            shutil.copy2(dst, dst.with_suffix(".bak"))
            notes.append(f"{dst.name} could not be read - saved a copy as "
                         f"{dst.with_suffix('.bak').name}")
    # a kept reel is not offered a second time under a new id: its window is taken out before
    # the count is applied, so the free windows still fill the list
    spans = [(k.get("start_sec", 0), k["end_sec"]) for k in kept
             if k.get("end_sec", 0) > k.get("start_sec", 0)
             # (the edit changed under it: its window shows something else now and is free again)
             and same_footage(k.get("footage") or [], footage(timeline, k["start_sec"], k["end_sec"])
                              if k.get("footage") else [])]
    free = lambda c: not any(_overlap(c["start_sec"], c["end_sec"], a, b)
                             > MAX_OVERLAP * min(c["end_sec"] - c["start_sec"], b - a)
                             for a, b in spans)
    picked, fallback = [c for c in picked if free(c)], [c for c in fallback if free(c)]
    picked.sort(key=lambda c: (bool(c.get("broll_inside")), -c["score"]))
    cands = _dedupe(picked, count)
    if len(cands) < count:  # top up with deterministic windows that do not overlap
        n = len(cands)
        cands = _dedupe(cands + fallback, count)
        if picked and len(cands) > n:
            notes.append(f"{len(cands) - n} candidate(s) topped up deterministically")
    if not cands and kept:
        notes.append("no new candidate outside the reels you already kept")
    taken = {c.get("id") for c in kept}
    # never reuse an id that a kept candidate or a finished reel video already carries
    ids = (f"reel_{n:02d}" for n in range(1, 10000))
    ids = (i for i in ids if i not in taken and not (reels_dir / f"{i}.mp4").is_file())
    out = []
    for c in cands:
        a, b = c["start_sec"], c["end_sec"]
        opener = c["segs"][0]["text"].strip()  # what the viewer actually hears first
        ai_hook = (c.get("hook") or "").strip()
        title = (c.get("title") or "").strip()
        row = {
            "id": next(ids), "title": title,
            "hook_banner": fallback_hook_banner({**c, "title": title, "hook": opener}),
            "hook": opener, "reason": (c.get("reason") or "").strip(),
            "score": c["score"], "vibe_tags": _vibe_tags(c.get("vibe_tags"), c["segs"],
                                                         c["score"], settings),
            "start_sec": a, "end_sec": b, "footage": footage(timeline, a, b),
            "duration_sec": round(b - a, 2), "start_ts": fmt_ts(a), "end_ts": fmt_ts(b),
            "recommended_framing": DEFAULT_FRAMING,
            "transcript_excerpt": _excerpt(c["segs"]),
            "scene_ids": sorted({s["scene_id"] for s in c["segs"]},
                                key=[x["scene_id"] for x in timeline].index),
            "source": c["source"],
            "subtitle_cues": _cue_dicts(subtitle_cues(speech, a, b)),
            "cues_edited": False,
        }
        if ai_hook and _norm_word(ai_hook) != _norm_word(opener):
            row["ai_hook"] = ai_hook
        if c.get("ai_range"):  # the AI's raw pick, before hook anchoring / snapping
            row["ai_range"] = c["ai_range"]
        if c.get("broll_inside"):  # could not be avoided: the UI warns about it
            row["broll_inside"] = c["broll_inside"]
            notes.append(f"{row['id']}: standalone music-only B-roll inside at "
                         + ", ".join(f"{fmt_ts(x)}-{fmt_ts(y)}" for x, y in c["broll_inside"]))
        out.append(row)
    result = {"status": status, "model": model,
              "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "language": lang, "video": {"path": str(final), "duration_sec": duration},
              "usable_range_sec": [round(lo, 2), round(hi, 2)],
              "candidates": out + kept, "notes": notes}
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(dst)
    print(f"[reels_maker] {len(out)} candidate(s) saved to {dst} (status: {status})"
          + (f", {len(kept)} manual / edited / rendered kept" if kept else ""))
    for n in notes:
        print(f"[reels_maker] note: {n}")
    result["path"] = str(dst)
    return result


# ---------------------------------------------------------------- subtitles ----------------
_FILTERS = {}
# keg-only libass builds (Homebrew `ffmpeg-full`) that are not on PATH by default
SUBTITLE_FFMPEGS = ("/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",
                    "/usr/local/opt/ffmpeg-full/bin/ffmpeg")


def has_filter(name, ffmpeg="ffmpeg"):
    """True when this FFmpeg build ships the filter (e.g. 'ass' needs libass)."""
    if ffmpeg not in _FILTERS:
        try:
            out = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                                 encoding="utf-8", errors="replace").stdout
        except OSError:
            out = ""
        _FILTERS[ffmpeg] = {p[1] for p in (ln.split() for ln in out.splitlines()) if len(p) > 2}
    return name in _FILTERS[ffmpeg]


def subtitle_ffmpeg():
    """An FFmpeg binary with libass: PATH ffmpeg first, then known keg-only builds."""
    for cand in ("ffmpeg", *SUBTITLE_FFMPEGS):
        if (cand == "ffmpeg" or Path(cand).is_file()) and has_filter("ass", cand):
            return cand
    return None


_CLAUSE_END = (",", ";", ":", ".", "!", "?", "…", "-", "—")


def _balanced(words):
    """One clause -> balanced 2-4 word bursts (aiming at ~3 words)."""
    n = len(words)
    lo, hi = CUE_WORDS
    if n <= hi:
        return [words]
    k = min(max(math.ceil(n / hi), round(n / 3)), n // lo)
    size, extra = divmod(n, k)
    out, i = [], 0
    for c in range(k):
        step = size + (1 if c < extra else 0)
        out.append(words[i:i + step])
        i += step
    return out


def _chunk_words(words):
    """Snappy Reels-style 2-4 word bursts: break at clause punctuation first (never glue two
    clauses into one caption), then balance each clause. A lone trailing word joins the
    previous burst only across soft punctuation (",;:") and within 4 words."""
    w = lambda x: x[-1] if isinstance(x, tuple) else x
    clauses, cur = [], []
    ordinal = lambda x, after: re.search(r"\d\.$", w(x)) and w(after)[:1].islower()  # "3. günümüz" (third)
    for x, after in zip(words, [*words[1:], None]):
        cur.append(x)
        if after and ordinal(x, after):
            continue
        if len(cur) >= CUE_WORDS[0] and w(x).rstrip("\"'”)»").endswith(_CLAUSE_END):
            clauses.append(cur)
            cur = []
    if cur:
        if len(cur) < CUE_WORDS[0] and clauses and len(clauses[-1]) < CUE_WORDS[1] \
                and not w(clauses[-1][-1]).rstrip("\"'”)»").endswith((".", "!", "?", "…")):
            clauses[-1] += cur
        else:
            clauses.append(cur)
    out = [chunk for cl in clauses for chunk in _balanced(cl)]
    for a, b in zip(out, out[1:]):
        if len(a) > 1 and len(b) < CUE_WORDS[1] and ordinal(a[-1], b[0]):
            b.insert(0, a.pop())
    return out


def subtitle_cues(speech, start, end):
    """[(t0, t1, text)] on the reel timeline [0, end-start], 2-4 word bursts. Word times are
    char-proportional estimates; only words spoken inside the reel are kept (so a filler word
    trimmed off the opening line never shows up as text)."""
    dur, cues = end - start, []
    for s in speech:
        if _overlap(s["t0"], s["t1"], start, end) <= 0:
            continue
        timed = [x for x in timed_words(s["text"], s["t0"], s["t1"])
                 if start <= (x[0] + x[1]) / 2 < end]
        for c in _chunk_words(timed) if timed else []:
            cues.append([max(0.0, c[0][0] - start), min(dur, c[-1][1] - start),
                         " ".join(w for _, _, w in c)])
    cues.sort(key=lambda c: c[0])
    for a, b in zip(cues, cues[1:]):
        a[1] = min(a[1], b[0] - 0.02)
    return [(a, b, txt) for a, b, txt in cues if b - a >= 0.25]


def _cue_dicts(cues):
    return [{"start": round(a, 2), "end": round(b, 2), "text": t} for a, b, t in cues]


def normalize_cues(cues, dur=None):
    """User-edited cues ([{start, end, text}] or [[start, end, text]], seconds from the reel
    start) -> sorted, clamped, non-overlapping [(t0, t1, text)]. Returns (cues, dropped)."""
    out, dropped = [], 0
    for c in cues or []:
        try:
            a, b, t = ((c.get("start"), c.get("end"), c.get("text")) if isinstance(c, dict)
                       else (c[0], c[1], c[2]))
            a, b = max(0.0, float(a)), float(b)
            if dur is not None:
                b = min(float(dur), b)
            lines = [" ".join(ln.split()) for ln in str(t or "").splitlines()]
            t = "\n".join(ln for ln in lines if ln)
        except (TypeError, ValueError, IndexError, AttributeError):
            dropped += 1
            continue
        if not t or not math.isfinite(a) or not math.isfinite(b) or b - a < 0.1:
            dropped += 1
            continue
        out.append([a, b, t])
    out.sort(key=lambda c: c[0])
    for a, b in zip(out, out[1:]):
        a[1] = min(a[1], b[0] - 0.02)
    keep = [(a, b, t) for a, b, t in out if b - a >= 0.1]
    return keep, dropped + len(out) - len(keep)


def extract_reel_cues(workspace_dir, start_sec, end_sec, settings=None):
    """Editable subtitle cues for a reel window: [{"start", "end", "text"}] (2-4 word bursts,
    seconds relative to 0.0 = start_sec), mapped from the transcripts via edit_plan.json.
    JSON-serializable: hand it to the UI, edit, pass back as render_reel(custom_cues=...)."""
    settings = settings if settings is not None else load_settings()
    _, speech, _, _, _ = _context(Path(workspace_dir), settings)
    return _cue_dicts(subtitle_cues(speech, float(start_sec), float(end_sec)))


def _candidates_path(workspace_dir):
    return Path(workspace_dir) / "outputs" / "reels_candidates.json"


def load_reel_cues(workspace_dir, candidate_id, settings=None):
    """Cues stored with a candidate in reels_candidates.json (user edits included), extracted
    fresh from the transcript when the candidate has none yet."""
    data = json.loads(_candidates_path(workspace_dir).read_text(encoding="utf-8"))
    c = next(x for x in data["candidates"] if x["id"] == candidate_id)
    if c.get("subtitle_cues") is not None:
        return c["subtitle_cues"]
    return extract_reel_cues(workspace_dir, c["start_sec"], c["end_sec"], settings)


def save_reel_cues(workspace_dir, candidate_id, cues):
    """Store user-edited cues with their candidate (marks it cues_edited). Returns the cleaned
    cues as saved. Raises StopIteration / FileNotFoundError for unknown candidates."""
    path = _candidates_path(workspace_dir)
    data = json.loads(path.read_text(encoding="utf-8"))
    c = next(x for x in data["candidates"] if x["id"] == candidate_id)
    clean, _ = normalize_cues(cues, c["end_sec"] - c["start_sec"])
    c["subtitle_cues"], c["cues_edited"] = _cue_dicts(clean), True
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return c["subtitle_cues"]


def _ass_time(t):
    cs = int(round(max(0.0, t) * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _srt_time(t):
    ms = int(round(max(0.0, t) * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_ass(cues, dst, font="Arial", size=92, margin_v=400, banner=None, banner_size=76,
              banner_sec=3.5, banner_full=False):
    """UTF-8 ASS laid out at 1080x1920 (libass scales it to any frame, so margins stay
    proportional between the 360x640 preview and the final).
    Reel: bottom subtitles - bold white, crisp dark outline + soft shadow, lifted `margin_v` px
    (~400 on 1920p) above the bottom edge, clear of the Reels/Shorts UI.
    Banner: optional top hook banner (`banner`) - bold white on a semi-opaque dark box
    (BorderStyle=3), top-centred (Alignment=8) at MarginV ~200 px. banner_full=True keeps it
    on screen for the whole reel (`banner_sec` = reel length, no fade); otherwise it shows
    0.0 s - `banner_sec` with a soft fade-out."""
    # override tags / backslashes stripped; an explicit line break in an edited cue -> \N
    clean = lambda t: r"\N".join(ln.strip() for ln in re.sub(r"[{}\\]", "", t).splitlines()
                                 if ln.strip())
    # BorderStyle=3: OutlineColour is the box fill (alpha 0x26 ~ 85% opaque), Outline = padding
    pad = max(10, round(banner_size * 0.24))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Reel,{font},{int(size)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,7,3,2,80,80,{int(margin_v)},1
Style: Banner,{font},{int(banner_size)},&H00FFFFFF,&H00FFFFFF,&H26101010,&H00000000,-1,0,0,0,100,100,0,0,3,{pad},0,8,90,90,{BANNER_MARGIN_V},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = [f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Reel,,0,0,0,,{clean(t)}"
              for a, b, t in cues]
    if banner and clean(banner):  # visible from the very first frame
        fade = "" if banner_full else "{\\fad(0,200)}"  # persistent banner: no fade at all
        events.insert(0, f"Dialogue: 1,{_ass_time(0)},{_ass_time(banner_sec)},Banner,,0,0,0,,"
                         f"{fade}{clean(banner)}")
    dst.write_text(head + "\n".join(events) + "\n", encoding="utf-8")


def srt_text(cues):
    return "\n".join(f"{n}\n{_srt_time(a)} --> {_srt_time(b)}\n{t}\n"
                     for n, (a, b, t) in enumerate(cues, 1))


def write_srt(cues, dst):
    dst.write_text(srt_text(cues), encoding="utf-8")


def video_captions(workspace_dir, settings=None, translate=None):
    """.srt text for the whole video (YouTube captions): sentences in blocks of at most two
    42-character lines, timed on the edit plan like the chapters. "" when nobody speaks.
    translate: list of sentences -> list of the same length in another language."""
    settings = settings if settings is not None else load_settings()
    sentences = []  # (text, its timed words)
    for s in _context(Path(workspace_dir), settings)[1]:
        words = iter(timed_words(s["text"], s["t0"], s["t1"]))
        sentences += [(x, [next(words) for _ in x.split()]) for x in SENTENCE_GAP.split(s["text"]) if x.strip()]
    if translate:
        sentences = [(new, timed_words(new, timed[0][0], timed[-1][1])) for new, (_, timed)
                     in zip(translate([x for x, _ in sentences]), sentences)]
    cues = []
    for sentence, timed in sentences:
        words = iter(timed)
        lines = textwrap.wrap(sentence, CAPTION_LINE, break_long_words=False, break_on_hyphens=False)
        for i in range(0, len(lines), 2):
            part = "\n".join(lines[i:i + 2])
            times = [next(words) for _ in part.split()]
            cues.append((times[0][0], times[-1][1], part))
    return srt_text(cues)


# ---------------------------------------------------------------- stage 2 ------------------
def _vcodec(quality="final"):
    hw = _h264_encoder() == "h264_videotoolbox"
    if quality == "preview":  # throwaway check render: speed over bits
        return (["-c:v", "h264_videotoolbox", "-b:v", PREVIEW_VBITRATE, "-profile:v", "high"]
                if hw else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
                            "-profile:v", "high"])
    if hw:
        return ["-c:v", "h264_videotoolbox", "-b:v", VBITRATE, "-profile:v", "high"]
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high"]


def _graph(framing, ass_file=None, w=W, h=H, scaler="lanczos"):
    """filter_complex producing [v]: w x h @ 30 fps, optional burned-in .ass (the .ass is laid
    out for 1080x1920 and libass scales it to the frame, so preview and final match)."""
    tail = f"fps={FPS},format=yuv420p" + (f",ass={ass_file}" if ass_file else "")
    if framing == "crop":
        return (f"[0:v]crop=trunc(ih*9/16/2)*2:ih,scale={w}:{h}:flags={scaler},setsar=1,"
                f"{tail}[v]")
    # blur_fill: blur at quarter res (cheap on a fanless laptop), upscale, dim; sharp 16:9 on top
    bw, bh = w // 4 // 2 * 2, h // 4 // 2 * 2
    return (f"[0:v]split=2[bgs][fgs];"
            f"[bgs]scale={bw}:{bh}:force_original_aspect_ratio=increase,"
            f"crop={bw}:{bh},gblur=sigma={max(2, round(10 * w / W))},"
            f"eq=brightness=-0.12:saturation=0.85,scale={w}:{h}:flags=bicubic[bg];"
            f"[fgs]scale={w}:-2:flags={scaler}[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,{tail}[v]")


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=width,height,r_frame_rate:format=duration", "-of", "json",
                          str(path)], capture_output=True, encoding="utf-8", errors="replace").stdout
    try:
        d = json.loads(out)
        st = d["streams"][0]
        num, den = st["r_frame_rate"].split("/")
        return {"width": st["width"], "height": st["height"],
                "fps": round(int(num) / int(den), 3), "duration": float(d["format"]["duration"])}
    except (ValueError, KeyError, IndexError, ZeroDivisionError):
        return {}


def reel_source(workspace_dir, quality="final"):
    """(long video to slice, notes). preview -> final_draft.mp4 (fast); final -> final_4k.mp4,
    falling back to final_draft.mp4 with a note when no final render exists yet."""
    out = Path(workspace_dir) / "outputs"
    draft, final = out / DRAFT_VIDEO, out / FINAL_VIDEO
    notes = []
    if quality == "preview":
        if draft.is_file() or not final.is_file():
            return draft, notes
        notes.append(f"{DRAFT_VIDEO} not found - preview sliced from {FINAL_VIDEO} (slower)")
        return final, notes
    if final.is_file():
        if draft.is_file():
            da, fa = ffprobe_duration(draft), ffprobe_duration(final)
            if fa is None:
                notes.append(f"{FINAL_VIDEO} could not be read (half-finished render, or "
                             f"ffprobe missing) - sliced from {DRAFT_VIDEO} instead")
                return draft, notes
            if final_is_old(out):  # its scenes and times may be those of an earlier edit
                notes.append(f"{FINAL_VIDEO} is older than the last draft - sliced from {DRAFT_VIDEO} instead")
                return draft, notes
            if da and fa and abs(da - fa) > 0.5:
                notes.append(f"{FINAL_VIDEO} ({fa:.1f}s) and {DRAFT_VIDEO} ({da:.1f}s) differ in "
                             f"length - re-render the outdated one so reel timestamps match")
        return final, notes
    notes.append(f"{FINAL_VIDEO} not found - sliced from {DRAFT_VIDEO} instead (draft "
                 f"quality). Render the final (renderer draft_mode off) for a crisp reel.")
    return draft, notes


def render_reel(workspace_dir, start_sec, end_sec, output_name, framing=DEFAULT_FRAMING,
                burn_subtitles=True, settings=None, quality="final", custom_cues=None,
                banner_text=None, banner_duration=None, skip_standalone_broll=None):
    """Render [start_sec, end_sec] of the long video as a vertical reel.
    skip_standalone_broll (None = settings, default on): leading / trailing standalone
    music-only B-roll is trimmed off the window (custom cues shift with the new start, so
    audio and subtitles stay in sync); B-roll in the middle is kept and reported as a warning.
    quality "preview": final_draft.mp4 (else final_4k.mp4) -> 360x640 reels/<name>_preview.mp4;
    quality "final": final_4k.mp4 (else final_draft.mp4) -> 1080x1920 reels/<name>.mp4.
    framing: "crop" (default, full-screen 9:16) or "blur_fill" (explicit opt-in).
    custom_cues: user-edited [{start, end, text}] (seconds from the reel start) used for the
    subtitles instead of the transcript. banner_text: top hook banner (None or "" = no banner;
    the CLI defaults it to the candidate's hook_banner). banner_duration: "full" (default via
    settings: banner stays visible for the whole reel, for viewers who scroll in late) or
    "intro" (first `banner_sec` s with a fade-out). Returns a result dict
    ({"ok": False, "error": ...} on failure, never raises for render problems)."""
    ws = Path(workspace_dir).expanduser().resolve()  # FFmpeg runs with cwd = reels folder
    settings = settings if settings is not None else load_settings()
    cfg = block_cfg(settings, "reels_maker", SETTINGS_SCHEMA)
    warnings = []
    if quality not in QUALITIES:
        warnings.append(f"unknown quality '{quality}', using 'final'")
        quality = "final"
    preview = quality == "preview"
    ow, oh = (PREVIEW_W, PREVIEW_H) if preview else (W, H)
    src, notes = reel_source(ws, quality)
    warnings += notes
    name = re.sub(r"[^\w.-]+", "_", str(output_name)).strip("._") or "reel"
    name = name[:-4] if name.lower().endswith(".mp4") else name
    name = f"{name}_preview" if preview and not name.endswith("_preview") else name
    out_dir = ws / "outputs" / "reels"
    dst = out_dir / f"{name}.mp4"
    fail = lambda msg: {"ok": False, "error": msg, "path": str(dst), "quality": quality,
                        "warnings": warnings}
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return fail("FFmpeg/ffprobe not found on PATH")
    if not src.is_file():
        return fail(f"neither {DRAFT_VIDEO} nor {FINAL_VIDEO} found in {src.parent} - render "
                    f"the long video first")
    plan = ws / "edit_plan.json"
    if plan.is_file() and plan.stat().st_mtime > src.stat().st_mtime + 1:
        warnings.append(f"edit_plan.json is newer than {src.name} - re-render it so reel "
                        f"timestamps and subtitles match the current edit")
    if framing not in FRAMINGS:
        warnings.append(f"unknown framing '{framing}', using '{DEFAULT_FRAMING}'")
        framing = DEFAULT_FRAMING
    total = ffprobe_duration(src) or 0.0
    start, end = max(0.0, float(start_sec)), min(float(end_sec), total)
    if end - start < 1.0:
        return fail(f"invalid range {start_sec}-{end_sec}s (video is {total:.1f}s)")
    lead = 0.0
    broll_cfg = (skip_standalone_broll if skip_standalone_broll is not None
                 else cfg.get("skip_standalone_broll", True))
    win = clean_reel_window(ws, start, end, {**settings, "reels_maker": {
        **(settings.get("reels_maker") or {}), "skip_standalone_broll": bool(broll_cfg)}})
    if win["trimmed_lead"] or win["trimmed_tail"]:
        lead = win["start_sec"] - start
        start, end = win["start_sec"], win["end_sec"]
        warnings.append(f"standalone music-only B-roll trimmed off the reel edges "
                        f"(start +{win['trimmed_lead']:.1f}s, end -{win['trimmed_tail']:.1f}s)")
    if win["broll_inside"]:
        warnings.append("standalone music-only B-roll inside the reel at "
                        + ", ".join(f"{fmt_ts(x)}-{fmt_ts(y)}" for x, y in win["broll_inside"])
                        + " - viewers may swipe when the talking stops; consider a tighter range")
    if framing == "crop":
        gap, longest = CAPTION_S[:2]
        cut = [f'"{sc["caption"]}"' for sc in win["timeline"] if sc.get("caption")
               and _overlap(start, end, sc["t0"] + gap, min(sc["t1"], sc["t0"] + gap + longest))]
        if cut:
            warnings.append("on-screen text may be cut off at the sides of a full-screen reel: "
                            + ", ".join(cut))
    if custom_cues is not None and lead > 0:  # cues were timed against the untrimmed start
        custom_cues = [(a - lead, b - lead, t) for a, b, t in normalize_cues(custom_cues)[0]
                       if b - lead > 0.1]  # cues on the trimmed-off lead vanish quietly
    dur = end - start
    if dur > 90:
        warnings.append(f"reel is {dur:.0f}s; Reels/Shorts perform best under 60s")
    out_dir.mkdir(parents=True, exist_ok=True)

    # text: always write sidecars, burn in only when libass is available
    banner = " ".join(str(banner_text or "").split())
    banner_duration = banner_duration or cfg["banner_duration"]
    if banner_duration not in BANNER_DURATIONS:
        warnings.append(f"unknown banner_duration '{banner_duration}', using 'full'")
        banner_duration = "full"
    banner_full = banner_duration == "full"
    banner_sec = dur if banner_full else min(float(cfg["banner_sec"]), dur)
    subs = {"requested": bool(burn_subtitles), "burned": False, "cues": 0,
            "source": None, "ass_path": None, "srt_path": None,
            "banner": banner or None, "banner_duration": banner_duration if banner else None,
            "banner_sec": round(banner_sec, 2) if banner else None}
    ass_name, ffmpeg, cues = None, "ffmpeg", []
    if burn_subtitles:
        if custom_cues is not None:
            cues, dropped = normalize_cues(custom_cues, dur)
            subs["source"] = "custom"
            if dropped:
                warnings.append(f"{dropped} edited subtitle cue(s) were empty, outside the reel "
                                f"or had invalid times and were skipped")
        else:
            subs["source"] = "transcript"
            try:
                _, speech, _, _, _ = _context(ws, settings)
                cues = subtitle_cues(speech, start, end)
            except (OSError, ValueError) as e:
                cues = []
                warnings.append(f"could not map transcript ({e})")
        subs["cues"] = len(cues)
        if not cues:
            warnings.append("no usable edited subtitle cues - rendered without subtitles"
                            if custom_cues is not None else
                            "no transcript speech in this range - rendered without subtitles")
    sidecars = []  # (temporary, final): moved into place only with the new video
    if cues or banner:
        ass = out_dir / f"{name}.ass"
        sidecars.append((out_dir / f"{name}.part.ass", ass))
        write_ass(cues, sidecars[-1][0], cfg["subtitle_font"], cfg["subtitle_size"],
                  cfg["subtitle_margin_v"], banner, cfg["banner_size"], banner_sec,
                  banner_full)
        subs["ass_path"] = str(ass)
        srt = out_dir / f"{name}.srt"
        if cues:
            sidecars.append((out_dir / f"{name}.part.srt", srt))
            write_srt(cues, sidecars[-1][0])
            subs["srt_path"] = str(srt)
        sub_ffmpeg = subtitle_ffmpeg()
        if sub_ffmpeg:
            ass_name, ffmpeg = sidecars[0][0].name, sub_ffmpeg
        else:
            warnings.append("this FFmpeg build has no libass ('ass' filter missing), so "
                            "subtitles / hook banner were NOT burned in; the reel rendered "
                            "without them. "
                            + (f"Upload {srt.name} as captions, or install" if cues else "Install")
                            + " an FFmpeg with libass (macOS: `brew install ffmpeg-full`, "
                              "picked up automatically) and re-render.")

    fade = min(0.25, dur / 4)
    graph = lambda ass_file: _graph(framing, ass_file, ow, oh,
                                    "bilinear" if preview else "lanczos")

    part = dst.with_name(f"{dst.stem}.part.mp4")  # the previous good reel stays until success

    def encode(ass_file):
        # cwd = reels folder, so the .ass is referenced by a bare (escape-free) file name
        cmd = [ffmpeg if ass_file else "ffmpeg", "-y", "-v", "error",
               "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
               "-i", str(src), "-filter_complex", graph(ass_file),
               "-map", "[v]", "-map", "0:a:0?",
               "-af", f"afade=t=in:d=0.08,afade=t=out:st={max(0.0, dur - fade):.3f}:"
                      f"d={fade:.3f}",
               "-t", f"{dur:.3f}",  # (the input -t restarts when a scene has other colour tags)
               "-r", str(FPS), "-fps_mode", "cfr", *_vcodec(quality),
               *(PREVIEW_AAC if preview else AAC),
               "-movflags", "+faststart", "-map_metadata", "-1", str(part)]
        r = subprocess.run(cmd, cwd=str(out_dir), capture_output=True, encoding="utf-8", errors="replace")
        return r.returncode == 0 and part.is_file(), (r.stderr.strip().splitlines() or ["?"])[-1]

    ok, err = encode(ass_name)
    if not ok and ass_name:  # libass present but failed (e.g. fonts): retry without text
        warnings.append(f"subtitle burn-in failed ({err}); rendered without subtitles")
        ass_name = None
        ok, err = encode(None)
    err = f"FFmpeg render failed: {err}"
    if ok:
        try:
            part.replace(dst)
        except OSError as e:  # e.g. Windows: the old reel is open in the player
            ok, err = False, f"could not replace {dst.name}, the previous reel is kept ({e})"
    if not ok:
        for tmp in (part, *(t for t, _ in sidecars)):
            tmp.unlink(missing_ok=True)
        return fail(err)
    for tmp, final in sidecars:
        try:
            tmp.replace(final)
        except OSError as e:  # the old sidecar stays: do not present it as this render's
            tmp.unlink(missing_ok=True)
            subs["ass_path" if final.suffix == ".ass" else "srt_path"] = None
            warnings.append(f"could not update {final.name} ({e})")
    subs["burned"] = bool(ass_name)
    info = _probe(dst)
    if info and (info["width"], info["height"]) != (ow, oh):
        warnings.append(f"unexpected output size {info['width']}x{info['height']}")
    res = {"ok": True, "path": str(dst), "quality": quality, "source_video": str(src),
           "framing": framing, "start_sec": round(start, 3), "end_sec": round(end, 3),
           "duration_sec": round(info.get("duration", dur), 3),
           "width": info.get("width"), "height": info.get("height"), "fps": info.get("fps"),
           "encoder": _h264_encoder(), "subtitles": subs, "warnings": warnings}
    if subs["burned"] and ffmpeg != "ffmpeg":
        res["ffmpeg"] = ffmpeg
    print(f"[reels_maker] {dst.name} ({quality}, from {src.name}): {res['width']}x"
          f"{res['height']} {res['duration_sec']:.2f}s {framing} | subtitles "
          f"{'burned in' if subs['burned'] else 'not burned'}"
          + (f" ({subs['source']}, {subs['cues']} cues)" if subs["cues"] else "")
          + (f" | banner '{banner}' 0-{banner_sec:.1f}s ({banner_duration})" if banner
             else " | no banner"))
    for w in warnings:
        print(f"[reels_maker] warning: {w}")
    return res


def _read_cues_file(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cues", data.get("subtitle_cues"))
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a JSON list of {{start, end, text}} cues")
    return data


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Reels / Shorts maker for the rendered long video")
    ap.add_argument("--workspace", default=str(ROOT / "workspace"))
    ap.add_argument("--settings", default=str(ROOT / "settings.json"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("suggest", help="propose candidates -> reels_candidates.json")
    sub.add_parser("backfill-banners", help="fill missing hook_banner in an older "
                                            "reels_candidates.json")
    cu = sub.add_parser("cues", help="print editable subtitle cues (JSON) for a reel window")
    cu.add_argument("--candidate", type=int, help="1-based index in reels_candidates.json")
    cu.add_argument("--start", type=float)
    cu.add_argument("--end", type=float)
    r = sub.add_parser("render", help="render one reel")
    r.add_argument("--candidate", type=int, help="1-based index in reels_candidates.json")
    r.add_argument("--start", type=float)
    r.add_argument("--end", type=float)
    r.add_argument("--name")
    r.add_argument("--framing", choices=FRAMINGS, default=DEFAULT_FRAMING,
                   help="crop = full-screen 9:16 (default); blur_fill = 16:9 over blurred "
                        "background (opt-in)")
    r.add_argument("--banner", help="top hook banner text (default: the candidate's "
                                    "hook_banner; \"\" disables it)")
    r.add_argument("--banner-duration", choices=BANNER_DURATIONS,
                   help="full = banner visible for the whole reel (default via settings); "
                        "intro = first banner_sec seconds with a fade-out")
    r.add_argument("--quality", choices=QUALITIES, default="final",
                   help="preview = fast 360x640 from final_draft.mp4 (else final_4k.mp4); "
                        "final = 1080x1920 from final_4k.mp4 (default)")
    r.add_argument("--cues", help="JSON file with edited [{start, end, text}] subtitle cues")
    r.add_argument("--no-subtitles", action="store_true")
    a = ap.parse_args(argv)
    settings = load_settings(a.settings)
    try:
        if a.cmd == "suggest":
            res = suggest_reels(a.workspace, settings)
            print(json.dumps(res["candidates"], indent=2, ensure_ascii=False))
            return 0
        if a.cmd == "backfill-banners":
            data = ensure_hook_banners(a.workspace)
            print(json.dumps({c["id"]: c["hook_banner"] for c in data.get("candidates", [])},
                             indent=2, ensure_ascii=False))
            return 0
        start, end, c = a.start, a.end, None
        if a.candidate:
            data = json.loads(_candidates_path(a.workspace).read_text(encoding="utf-8"))
            c = data["candidates"][a.candidate - 1]
            start = start if start is not None else c["start_sec"]
            end = end if end is not None else c["end_sec"]
        if start is None or end is None:
            ap.error(f"{a.cmd} needs --candidate N or --start/--end")
        if a.cmd == "cues":
            same = c and (a.start, a.end) == (None, None)
            cues = load_reel_cues(a.workspace, c["id"], settings) if same \
                else extract_reel_cues(a.workspace, start, end, settings)
            print(json.dumps(cues, indent=2, ensure_ascii=False))
            return 0
        custom = _read_cues_file(a.cues) if a.cues else None
        if custom is None and c and c.get("cues_edited") and (a.start, a.end) == (None, None):
            custom = c.get("subtitle_cues")  # the user's saved edits for this candidate
        name = a.name or (c["id"] if c else "reel")
        banner = a.banner if a.banner is not None else (fallback_hook_banner(c) if c else None)
        res = render_reel(a.workspace, start, end, name, a.framing, not a.no_subtitles,
                          settings, a.quality, custom, banner, a.banner_duration)
    except (FileNotFoundError, IndexError, KeyError, ValueError, StopIteration) as e:
        print(f"[reels_maker] ERROR: {e}")
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
