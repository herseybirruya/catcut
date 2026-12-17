"""Filler-word counter: finds a word the speaker says too often ("şey", "um", "like") in the
transcripts and tells the renderer where each one falls in the video, numbered in order.

Uses the cached Whisper segments only (no new transcription, no AI): a word's time is guessed
from its place in the segment text. Measured on a 20-minute Turkish talk: half of them within
0.16 s, nine in ten within 0.8 s.

Settings (settings["filler_counter"]): enabled (default off), word (default "şey").
"""
import re
import unicodedata

SETTINGS_SCHEMA = {
    "enabled": {"type": "bool", "default": False,
                "label": "Count a filler word on screen (small counter in the corner)"},
    "word": {"type": "text", "default": "şey", "label": "Word to count"},
}
# After these the word is an ordinary noun ("bir şey" = something), not a filler: not counted.
NOT_AFTER = {"bir", "her", "hiçbir", "birçok", "çok", "az", "başka", "öyle", "böyle", "şöyle",
             "aynı", "o", "bu", "şu", "ne"}
SUMMARY = {"tr": "Bu videoda {n} kez “{w}” dedim",
           "en": "I said “{w}” {n} times in this video"}
SUMMARY_S = 3.5  # the summary stays this long at the end of the last talking scene
_WORD = re.compile(r"\w+", re.UNICODE)


def _norm(s):
    return unicodedata.normalize("NFC", s).casefold()


def _cfg(settings):
    c = settings.get("filler_counter")
    c = c if isinstance(c, dict) else {}
    word = " ".join(_norm(str(c.get("word") or "")).split())
    return bool(c.get("enabled")) and bool(_WORD.fullmatch(word or "-")), word


def hits(segments, word):
    """Clip times (seconds) where `word` is said as a filler, in order."""
    out = []
    # the word itself, or with its last letter stretched ("şeyy", "ummm")
    pat = re.compile(re.escape(word) + (re.escape(word[-1]) + "*" if word else ""))
    for s in segments or ():
        try:
            text, a, b = _norm(str(s["text"])), float(s["start"]), float(s["end"])
        except (KeyError, TypeError, ValueError):
            continue
        tokens = list(_WORD.finditer(text))
        for i, m in enumerate(tokens):
            if not pat.fullmatch(m.group()) or (i and tokens[i - 1].group() in NOT_AFTER):
                continue
            out.append(a + (b - a) * m.start() / max(1, len(text)))
    return sorted(out)


def marks(chapters, index, settings):
    """({scene_id: [(seconds into the scene, running number)]}, {scene_id: summary text}, total)
    for the talking scenes of the plan, in playing order. Empty when the counter is off."""
    on, word = _cfg(settings)
    if not on:
        return {}, {}, 0
    clips = index.get("clips", {})
    out, n, last = {}, 0, None
    for ch in chapters:
        for s in ch.get("scenes", []):
            if s.get("role") != "a_roll":
                continue
            last = s
            segs = (clips.get(s.get("clip_id")) or {}).get("transcript_segments")
            here = [t - s["start"] for t in hits(segs, word) if s["start"] <= t < s["end"]]
            if here:
                out[s["scene_id"]] = [(round(t, 3), n + k) for k, t in enumerate(here, 1)]
                n += len(here)
    lang = str(settings.get("general", {}).get("language") or "tr")[:2]
    note = {last["scene_id"]: SUMMARY.get(lang, SUMMARY["en"]).format(n=n, w=word)} \
        if n and last else {}
    print(f"[filler_counter] “{word}”: {n} time(s) in the video"
          + (" (time guessed from its place in the sentence)" if n else ""))
    return out, note, n
