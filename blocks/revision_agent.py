"""revision_agent: small edits of an existing edit_plan.json ("swap by tag", one-line requests).

Pure functions on an already loaded plan: nothing here reads or writes files (ui_server owns the
plan file, its backup and Undo). A revision is a list of small patches:

  {"op": "remove_scene",   "scene_id"}
  {"op": "remove_cutaway", "scene_id", "clip_id"}      B-roll shown over a talking scene
  {"op": "trim",           "scene_id", "duration"}     shorter only, never mid-sentence
  {"op": "move",           "scene_id", "to": "start|end|before|after", "target_scene_id"}
  {"op": "swap_clip",      "scene_id", "clip_id" + "start", or only "tag" (best match is used)}
  {"op": "set_effect",     "scene_id", "effect", "enabled"}
  {"op": "set_caption",    "scene_id", "text", "style": "title|price"}   no text = remove it

Common requests (tr / en) become patches locally, with 0 tokens: only when every word of the
sentence is understood. Anything else goes to the AI provider, which gets the plan summary and
tags (never video, file names or transcripts). Every patch, wherever it comes from, is checked
here before it touches the plan; one that does not fit is skipped and reported.
Texts for the screen are [tr, en] pairs, like the string table of the UI.

In a request "scene 3" is the 3rd scene of the whole video, intro/outro files not counted.
"""
import copy
import math
import re
import unicodedata
from collections import Counter
from pathlib import Path

from .ai_director import (MUTE_TAGS, SHAKY_FLAGS, SKIP_FLAGS, _balanced, _cfg, _overlay_chains,
                          _pool_window, _usable_speech, _used)

SETTINGS_SCHEMA = {}        # nothing to configure: floors and topic_keywords come from ai_director
LOCKED_ROLES = ("intro", "outro")
PRIVACY_TAGS = ("child_visible", "plate_visible")  # warnings, not subjects: never offered as tags
EFFECTS = {"punch_in": ("yakınlaştırma", "zoom"), "bw_dramatic": ("siyah beyaz", "black & white"),
           "voice_distort": ("bozuk ses", "distorted voice"), "cat_walk": ("kedi geçişi", "cat walking by"),
           "cat_like": ("beğen düğmesine pati", "cat pressing like")}
MAX_OPTIONS = 24            # swap candidates returned per request
SHORTEN_TO = 0.6            # "shorten scene 3" without a number keeps this share
LENGTH_SLACK = 1.1          # a target length counts as reached up to this much over it
MIN_OVERLAY_S = 0.5         # same floor as the scene editor
CAPTION_MAX = 80            # same limit as the scene editor


class EditError(ValueError):
    """An edit that does not fit the plan; `text` is the [tr, en] reason shown to the user."""

    def __init__(self, tr, en, unchanged=False):
        super().__init__(f"{tr} / {en}")
        self.text, self.unchanged = [tr, en], unchanged


def context(index, settings, pool_ids=None):
    """What the edits need besides the plan. pool_ids: clips that may be swapped in (the caller
    leaves out the intro/outro files). The pool is in recording order."""
    clips = index.get("clips", {})
    pool = {cid: c for cid, c in sorted(clips.items(), key=lambda x: Path(x[1].get("path") or ""))
            if c.get("duration") and not SKIP_FLAGS & set(c.get("flags", []))
            and (pool_ids is None or cid in pool_ids)}
    return {"clips": clips, "pool": pool, "cfg": _cfg(settings),
            "mute": settings.get("audio", {}).get("mute_broll_audio", True)}


def _is_locked(sc):
    return sc.get("role") in LOCKED_ROLES


def _length(sc):
    return float(sc.get("end", 0)) - float(sc.get("start", 0))


def _total(plan):
    return sum(_length(s) for ch in plan.get("chapters", []) for s in ch.get("scenes", []))


def _story(plan):
    return [s for ch in plan.get("chapters", []) for s in ch.get("scenes", []) if not _is_locked(s)]


def _locate(plan, scene_id):
    for ci, ch in enumerate(plan.get("chapters", [])):
        for si, s in enumerate(ch.get("scenes", [])):
            if s.get("scene_id") == scene_id:
                return ci, si
    raise EditError("Sahne bulunamadı", "Scene not found")


def _clip_name(ctx, cid):
    return Path(str((ctx["clips"].get(cid) or {}).get("path") or cid)).stem


def _subject_tags(tags):
    return [t for t in tags or [] if t not in PRIVACY_TAGS]


# ---------------------------------------------------------------- swap by tag --------------
def _swap_target(plan, ci, si, overlay_idx=0):
    """What a swap replaces: a b_roll scene itself, or on a talking scene the cutaway shown over
    it (replacing the talking clip would replace what is being said). A cutaway that runs on
    across a cut is replaced as a whole. Returns (kind, [(item, offset)], seconds)."""
    sc = plan["chapters"][ci]["scenes"][si]
    if _is_locked(sc):
        raise EditError("Intro/Outro değiştirilemez", "Intro/outro scenes cannot be swapped")
    if sc.get("role") != "a_roll":
        return "scene", [(sc, 0.0)], _length(sc)
    chains = [c for c in _overlay_chains(plan["chapters"][ci]["scenes"]) if any(s is sc for s, *_ in c)]
    if not chains:
        raise EditError("Bu konuşmalı sahnenin üstünde değiştirilecek görüntü yok; klibi değiştirmek "
                        "konuşmayı da değiştirirdi",
                        "This talking scene has no cutaway to swap; replacing its clip would replace "
                        "what is being said")
    if not 0 <= overlay_idx < len(chains):
        raise EditError("Sahnenin üstünde bu görüntü yok", "The scene has no such cutaway")
    chain = chains[overlay_idx]
    return "overlay", [(o, a - chain[0][1]) for _, a, _, o in chain], chain[-1][2] - chain[0][1]


def _footage(item):
    """(start, end) inside the raw clip of a scene or a cutaway, exactly as _used() writes it."""
    if "clip_start" in item:
        return item["clip_start"], item["clip_start"] + item["duration"]
    return item["start"], item["end"]


def _busy(plan, pieces):
    """Footage in use per clip, without the pieces that are about to be replaced."""
    busy = _used(plan["chapters"])
    for item, _ in pieces:
        busy[item["clip_id"]].remove(_footage(item))
    return busy


def swap_options(plan, ci, si, ctx, tag="", overlay_idx=0, limit=MAX_OPTIONS):
    """Clips that can take the place of a B-roll shot: one free, speech-free window per clip,
    most shared tags first. `tags` counts every usable clip, before the tag filter."""
    kind, pieces, length = _swap_target(plan, ci, si, overlay_idx)
    current, busy = pieces[0][0], _busy(plan, pieces)
    start = _footage(current)[0]
    busy[current["clip_id"]].append((start, start + length))  # the same shot is not an option
    tag_key = lambda t: str(t).replace("_", " ").strip().lower()
    mine = {tag_key(t) for t in _subject_tags(current.get("tags"))}
    order = {cid: i for i, cid in enumerate(ctx["pool"])}
    counts, found = Counter(), []
    for cid, c in ctx["pool"].items():
        for g in _usable_speech(c):  # B-roll is muted: never show somebody talking without sound
            busy.setdefault(cid, []).append((g["start"], g["end"]))
        win = _pool_window({"clips": {cid: c}}, {}, busy, length, set(), set(), order, cid)
        if not win:
            continue
        tags = _subject_tags(c.get("tags"))
        counts.update(tag_key(t) for t in tags)
        if tag and tag_key(tag) not in map(tag_key, tags):
            continue
        shared = [t for t in tags if tag_key(t) in mine]
        same, shaky = cid == current["clip_id"], bool(SHAKY_FLAGS & set(c.get("flags", [])))
        tr, en = "Ortak etiket yok", "No shared tag"
        if same:
            tr, en = "Aynı klibin başka bir anı", "Another moment of the same clip"
        elif shared:
            tr, en = f"Ortak etiket: {', '.join(shared)}", f"Shared tags: {', '.join(shared)}"
        if shaky:
            tr, en = tr + " · titrek/bulanık", en + " · shaky/blurry"
        rank = (not shared, same, -len(shared), shaky,
                abs(order[cid] - order.get(current["clip_id"], 0)))
        found.append((rank, {"clip_id": cid, "filename": Path(str(c.get("path") or cid)).name,
                             "start": win[1], "end": round(win[1] + length, 2), "tags": tags,
                             "shared_tags": shared, "summary": c.get("visual_summary", ""),
                             "flags": c.get("flags", []), "reason": [tr, en]}))
    found.sort(key=lambda x: x[0])
    return {"target": kind, "overlay_idx": overlay_idx, "duration": round(length, 2),
            "current": {"clip_id": current["clip_id"], "start": round(start, 2),
                        "end": round(start + length, 2), "tags": _subject_tags(current.get("tags"))},
            "tags": [{"tag": t, "count": n}
                     for t, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))],
            "total": len(found), "options": [o for _, o in found[:limit]]}


def swap_clip(plan, ci, si, clip_id, start, ctx, overlay_idx=0):
    """Show `clip_id` from `start` instead, for exactly as long as before. Changes the plan."""
    kind, pieces, length = _swap_target(plan, ci, si, overlay_idx)
    clip, start = ctx["pool"].get(clip_id), float(start)
    if not clip:
        raise EditError("Bu klip kullanılamaz", "This clip cannot be used")
    if not math.isfinite(start) or start < 0:
        raise EditError("Geçersiz başlangıç saniyesi", "Invalid start second")
    if start + length > clip["duration"] + 0.01:
        left = max(0.0, clip["duration"] - start)
        raise EditError(f"Klip kısa: {length:.1f} sn gerekiyor, buradan sonra {left:.1f} sn var",
                        f"Clip too short: {length:.1f}s needed, {left:.1f}s left from there")
    if any(start < e - 0.01 and start + length > b + 0.01
           for b, e in _busy(plan, pieces).get(clip_id, [])):
        raise EditError("Klibin bu bölümü videoda zaten kullanılıyor",
                        "This part of the clip is already used in the video")
    tags = clip.get("tags", [])
    for item, offset in pieces:
        if kind == "overlay":
            item.update(clip_id=clip_id, clip_start=round(start + offset, 2), tags=tags)
            item.pop("topic", None)  # it no longer shows the topic the director matched
        else:
            item.update(clip_id=clip_id, start=round(start, 2), end=round(start + length, 2),
                        tags=tags, reason="swapped",
                        mute_original_audio=bool(ctx["mute"] or MUTE_TAGS & set(tags)))
            for k in ("key_shot", "suggested_effects"):  # belonged to the old shot
                item.pop(k, None)
    return kind


# ---------------------------------------------------------------- patches ------------------
def _remove_scene(plan, ci, si, p, ctx, numbers):
    if len(_story(plan)) <= 1:
        raise EditError("videodaki son sahne silinemez", "the last scene of the video cannot be removed")
    del plan["chapters"][ci]["scenes"][si]
    if not plan["chapters"][ci]["scenes"]:
        del plan["chapters"][ci]
    return "silinir", "is removed"


def _remove_cutaway(plan, ci, si, p, ctx, numbers):
    sc = plan["chapters"][ci]["scenes"][si]
    keep = [o for o in sc.get("overlays") or [] if o["clip_id"] != p.get("clip_id")]
    if len(keep) == len(sc.get("overlays") or []):
        raise EditError("üstünde bu görüntü yok", "has no such cutaway")
    sc["overlays"] = keep
    name = _clip_name(ctx, p["clip_id"])
    return (f"üstündeki “{name}” görüntüsü kalkar, konuşma kalır",
            f"loses its “{name}” cutaway, the speech stays")


def _trim(plan, ci, si, p, ctx, numbers):
    sc = plan["chapters"][ci]["scenes"][si]
    want, start, end = float(p.get("duration", 0)), float(sc["start"]), float(sc["end"])
    if not math.isfinite(want) or want <= 0:
        raise EditError("geçersiz süre", "invalid duration")
    talking = sc.get("role") == "a_roll"
    floor = ctx["cfg"]["min_scene_duration_sec" if talking else "min_broll_duration_sec"]
    new_end = start + max(want, floor)
    if talking:
        segs = sorted((g for g in (ctx["clips"].get(sc["clip_id"]) or {}).get("transcript_segments", [])
                       if g["end"] > start + 0.05 and g["start"] < end - 0.05), key=lambda g: g["start"])
        stops, pad = [], ctx["cfg"]["speech_pad_after_sec"]
        for g, following in zip(segs, [x["start"] for x in segs[1:]] + [end]):
            stop = min(end, max(g["end"], min(g["end"] + pad, following)))
            if stop - start >= floor:
                stops.append(stop)
        if segs:  # end of the last sentence that fits, or at least of the first one
            new_end = max([x for x in stops if x <= new_end + 0.05], default=min(stops, default=end))
    if new_end > end - 0.1:
        raise EditError("daha fazla kısalamaz" + (", cümle ortasından kesilirdi" if talking else ""),
                        "cannot get any shorter" + (", it would cut a sentence" if talking else ""))
    sc["end"] = round(new_end, 2)
    if sc.get("overlays"):
        fit = [{**o, "duration": round(min(o["duration"], new_end - start - o["offset_sec"]), 2)}
               for o in sc["overlays"]]
        sc["overlays"] = [o for o in fit if o["duration"] >= MIN_OVERLAY_S]
    return (f"{end - start:.1f} saniyeden {new_end - start:.1f} saniyeye iner",
            f"goes from {end - start:.1f}s to {new_end - start:.1f}s")


def _move(plan, ci, si, p, ctx, numbers):
    chapters, to = plan["chapters"], p.get("to")
    if to == "start":
        tc, ts = 0, sum(map(_is_locked, chapters[0]["scenes"][:1]))
        where = "en başa alınır", "moves to the start"
    elif to == "end":
        tc = len(chapters) - 1
        ts = len(chapters[tc]["scenes"]) - sum(map(_is_locked, chapters[tc]["scenes"][-1:]))
        where = "en sona alınır", "moves to the end"
    elif to in ("before", "after"):
        tc, ts = _locate(plan, p.get("target_scene_id"))
        target = chapters[tc]["scenes"][ts]
        if target.get("role") == ("intro" if to == "before" else "outro"):
            raise EditError("intro'nun önüne, outro'nun arkasına sahne konmaz",
                            "nothing goes before the intro or after the outro")
        n = numbers.get(target["scene_id"])
        tr, en = (f"{n}. sahnenin", f"scene {n}") if n else (target["role"], f"the {target['role']}")
        where = ((f"{tr} önüne alınır", f"moves before {en}") if to == "before"
                 else (f"{tr} arkasına alınır", f"moves after {en}"))
        ts += to == "after"
    else:
        raise EditError("geçersiz hedef", "invalid target")
    if tc == ci and ts in (si, si + 1):
        raise EditError("zaten orada", "is already there", unchanged=True)
    if tc != ci and len(chapters[ci]["scenes"]) <= 1:
        raise EditError("bölümdeki tek sahne taşınamaz", "the only scene of a chapter cannot be moved")
    sc = chapters[ci]["scenes"].pop(si)
    chapters[tc]["scenes"].insert(ts - (tc == ci and ts > si), sc)
    return where


def _swap(plan, ci, si, p, ctx, numbers):
    if not p.get("clip_id"):
        options = swap_options(plan, ci, si, ctx, p.get("tag") or "", limit=1)["options"]
        if not options:
            raise EditError("uygun, kullanılmamış başka görüntü yok", "no other unused footage fits")
        p.update(clip_id=options[0]["clip_id"], start=options[0]["start"])
    kind = swap_clip(plan, ci, si, p["clip_id"], p.get("start", 0), ctx)
    name = _clip_name(ctx, p["clip_id"])
    if kind == "overlay":
        return f"üstündeki görüntü “{name}” olur", f"gets “{name}” as its cutaway"
    return f"yerine “{name}” gelir", f"is replaced by “{name}”"


def _set_effect(plan, ci, si, p, ctx, numbers):
    sc, effect, on = plan["chapters"][ci]["scenes"][si], p.get("effect"), bool(p.get("enabled", True))
    if effect not in EFFECTS:
        raise EditError("bilinmeyen efekt", "unknown effect")
    now = sc.pop("effects", None) or []
    now = {k for k, v in now.items() if v} if isinstance(now, dict) else set(now)
    had, now = effect in now, (now | {effect}) if on else (now - {effect})
    if now:
        sc["effects"] = [e for e in EFFECTS if e in now]
    if had == on:
        raise EditError("zaten öyle", "is already so", unchanged=True)
    tr, en = EFFECTS[effect]
    return ((f"“{tr}” efekti alır", f"gets the “{en}” effect") if on
            else (f"“{tr}” efekti kalkar", f"loses the “{en}” effect"))


def _set_caption(plan, ci, si, p, ctx, numbers):
    sc, text = plan["chapters"][ci]["scenes"][si], " ".join(str(p.get("text") or "").split())
    if len(text) > CAPTION_MAX:
        raise EditError(f"yazı en çok {CAPTION_MAX} karakter olabilir", f"can have {CAPTION_MAX} characters at most")
    had = sc.pop("caption", None)
    if not text:
        if not had:
            raise EditError("üstünde yazı yok", "has no on-screen text", unchanged=True)
        return "üstündeki yazı kalkar", "loses its on-screen text"
    price = p.get("style") == "price"
    sc["caption"] = {"text": text, "style": "price" if price else "title"}
    return ((f"“{text}” fiyat etiketini alır", f"gets the price tag “{text}”") if price
            else (f"“{text}” başlığını alır", f"gets the title “{text}”"))


OPS = {"remove_scene": _remove_scene, "remove_cutaway": _remove_cutaway, "trim": _trim,
       "move": _move, "swap_clip": _swap, "set_effect": _set_effect,
       "set_caption": _set_caption}
PATCH_KEYS = ("op", "scene_id", "clip_id", "start", "tag", "duration", "to", "target_scene_id",
              "effect", "enabled", "text", "style")


def apply_patches(plan, patches, ctx):
    """Check and apply patches in order on a COPY of the plan. Returns (new_plan, applied,
    skipped); both lists hold {"patch", "text": [tr, en]}. An applied patch is complete (the clip
    chosen for a tag is filled in), so the returned list gives the same result again."""
    plan = copy.deepcopy(plan)
    numbers = {s.get("scene_id"): n for n, s in enumerate(_story(plan), 1)}  # as the user sees them
    applied, skipped = [], []
    for raw in patches:
        p, label = {}, ("", "")
        try:
            if not isinstance(raw, dict) or raw.get("op") not in OPS:
                raise EditError("Bilinmeyen işlem", "Unknown operation")
            p = {k: raw[k] for k in PATCH_KEYS if raw.get(k) not in (None, "")}
            ci, si = _locate(plan, p.get("scene_id"))
            sc = plan["chapters"][ci]["scenes"][si]
            if _is_locked(sc):
                raise EditError("Intro/Outro sahnesi değiştirilemez", "Intro/outro scenes cannot be edited")
            n, tags = numbers[sc["scene_id"]], "".join(f", {t}" for t in _subject_tags(sc.get("tags"))[:2])
            talk = sc.get("role") == "a_roll"
            label = (f"{n}. sahne ({'konuşma' if talk else 'B-roll'}{tags}, {_length(sc):.1f} sn)",
                     f"Scene {n} ({'talking' if talk else 'B-roll'}{tags}, {_length(sc):.1f}s)")
            text = OPS[p["op"]](plan, ci, si, p, ctx, numbers)
            applied.append({"patch": p, "text": [f"{a} {b}" for a, b in zip(label, text)]})
        except EditError as e:
            skipped.append({"patch": p, "unchanged": e.unchanged,
                            "text": [f"{a}: {b}" if a else b for a, b in zip(label, e.text)]})
        except (TypeError, ValueError, KeyError, AttributeError):
            skipped.append({"patch": p, "unchanged": False,
                            "text": ["Okunamayan değişiklik atlandı", "Unreadable change skipped"]})
    return plan, applied, skipped


def _shorten_video(plan, seconds, ctx):
    """Patches that bring the whole video down to about `seconds`: scenes are dropped evenly over
    the video (opening, closing beat and starred shots stay), then the longest ones are trimmed."""
    before = _total(plan)
    if seconds >= before - 0.5 or seconds <= 0:
        raise EditError(f"Video şu an {before:.0f} saniye; bu kutu videoyu yalnız kısaltır. Daha uzun video için "
                        "hedef süreyi değiştirip yeniden Taslak Oluştur", f"The video is {before:.0f}s long and this box "
                        "can only make it shorter. For a longer one, change the target length and create a new draft")
    story = _story(plan)
    rest = [s for s in story[1:-1] if not s.get("key_shot") and not s.get("final_beat")]
    room = max(0.0, seconds - (before - sum(map(_length, rest))))
    kept = set(_balanced([(_length(s), 0, s["scene_id"]) for s in rest], room))
    patches = [{"op": "remove_scene", "scene_id": s["scene_id"]} for s in rest if s["scene_id"] not in kept]
    work = apply_patches(plan, patches, ctx)[0]
    for s in sorted(_story(work), key=_length, reverse=True):
        over = _total(work) - seconds
        if over <= 1:
            break
        work, done, _ = apply_patches(work, [{"op": "trim", "scene_id": s["scene_id"],
                                              "duration": max(0.1, _length(s) - over)}], ctx)
        patches += [d["patch"] for d in done]
    after, note = _total(work), None
    if after > seconds * LENGTH_SLACK:
        note = [f"{seconds:.0f} saniyeye inemiyor: intro/outro, açılış, kapanış ve yıldızlı sahneler "
                f"korunuyor; en kısa hali {after:.0f} saniye",
                f"Cannot reach {seconds:.0f}s: intro/outro, opening, closing and starred scenes are "
                f"kept; the shortest cut is {after:.0f}s"]
    return patches, note


# ---------------------------------------------------------------- requests, 0 tokens --------
# Subject -> spoken words (no accents), next to the user's own ai_director.topic_keywords.
TOPICS = {
    "sunset": ["gun batimi", "gunbatimi"], "sunrise": ["gun dogumu", "gundogumu"],
    "boat": ["tekne", "vapur", "feribot", "ferry", "ship", "gemi"],
    "beach": ["plaj", "sahil", "kumsal"], "sea": ["deniz", "ocean", "okyanus"],
    "moon": ["ay", "dolunay", "mehtap", "full moon", "moonlight"],
    "motorcycle": ["motor", "motosiklet", "motorbike", "scooter"], "road": ["yol"],
    "market": ["pazar", "gece pazari", "carsi", "night market", "bazaar"],
    "food": ["yemek", "sokak yemegi", "street food", "meal"], "cafe": ["kafe", "coffee"],
    "night": ["gece"], "city": ["sehir", "sehr"], "mountain": ["dag"], "forest": ["orman"],
    "scenic": ["manzara", "view", "landscape"], "sky": ["gokyuzu"], "crowd": ["kalabalik"],
    "party": ["parti"], "dance": ["dans", "dancing"], "walking": ["yuruyus", "yurume"],
    "talking": ["konusma", "sohbet"], "car": ["araba"], "dog": ["kopek"], "cat": ["kedi"],
    "waterfall": ["selale"], "temple": ["tapinak"], "pool": ["havuz"], "hotel": ["otel"],
    "rain": ["yagmur"], "child": ["cocuk"], "plate": ["plaka"],
}
FILLER = set("lutfen please tum butun all the olan iceren gecen gorunen gozuken bulunan with of that "
             "have has a an containing showing videodan videodaki videonun from video biraz".split())
CARDINALS = {w: n for n, pair in enumerate((
    "bir one", "iki two", "uc three", "dort four", "bes five", "alti six", "yedi seven",
    "sekiz eight", "dokuz nine", "on ten"), 1) for w in pair.split()}
ORDINALS = {w: n for n, pair in enumerate((
    "birinci", "ikinci second", "ucuncu third", "dorduncu fourth", "besinci fifth", "altinci sixth",
    "yedinci seventh", "sekizinci eighth", "dokuzuncu ninth", "onuncu tenth"), 1) for w in pair.split()}
TENS = {"on": 10, "yirmi": 20, "otuz": 30, "kirk": 40, "elli": 50, "altmis": 60, "yetmis": 70, "seksen": 80, "doksan": 90}
ORDINALS |= {w: n for w, n in zip(("yirminci", "otuzuncu", "kirkinci", "ellinci", "altmisinci", "yetmisinci", "sekseninci",
                                   "doksaninci"), range(20, 100, 10))}
# Common Turkish endings in any order, or an English plural: tekneli, teknelerin, boats.
ENDING = r"(?=.{0,12}$)(?:l[ae]r|l[iu]|[iu]m|s?[iu]|n?[iu]n|[yn]?[ae]|n?[dt][ae]n?|y?l[ae]|ki|s)*"
# Verb endings that still mean "do it": silin, silelim, siler misin, silebilir misin - never silme.
ASK = r"(?:[iu]n(?:iz)?|[ae]lim|[aeiu]?r mis[iu]n(?:iz)?|[ae]bilir mis[iu]n(?:iz)?|s[ae]n[ae])?"
SCENE = r"(?:sahne\w*|scenes?|klip\w*|clips?|shots?)"
NUM = rf"(\d+(?:[.,]\d+)?|\d+ bucuk|bir bucuk|yarim|half a|{'|'.join(CARDINALS)})"
UNIT = r"(dakika|dk|minutes?|mins?|saniye|sn|seconds?|secs?)"
TIME = rf"{NUM} ?{UNIT}(?:(?: and)? {NUM} ?{UNIT})?"
DOWN_TO = rf"(?:y[ae]|lig[ae]) (?:indir|dusur|kisalt){ASK}"  # "1 dakika kisalt" = BY one minute
SHORTEN_VIDEO = (
    rf"(?:(?:bu )?(?:videoyu|videonun suresini|taslagi|filmi) )?(?:toplam )?{TIME}{DOWN_TO}",
    rf"(?:(?:bu )?(?:video|videoyu|taslagi|filmi) )?{TIME}(?:lik)? (?:yap{ASK}|olsun)",
    rf"(?:make|get) (?:the |this )?(?:whole |entire )?(?:video|draft|it) {TIME}(?: long)?",
    rf"(?:cut|shorten|reduce|trim|get|bring) (?:the |this )?(?:whole |entire )?(?:video|draft|it)"
    rf"(?: down)? to {TIME}")
TRIM_SCENE = (rf"(.*{SCENE}) {TIME}{DOWN_TO}",
              rf"(?:trim|shorten|cut|reduce) (.*{SCENE}(?: #?\d+)?) to {TIME}",
              rf"(.*{SCENE}) {TIME} (?:yap{ASK}|olsun)", rf"make ({SCENE} #?\d+) {TIME}(?: long)?",
              rf"({SCENE} #?\d+) should be {TIME}(?: long)?")
VIDEO = r"(?:bu |this |the )?(?:videoyu|videodan|taslagi|filmi|video|draft)"
SHORTEN_VIDEO_BY = (rf"{VIDEO} {TIME} (?:kisalt|kirp|kes){ASK}", rf"(?:shorten|cut|trim) {VIDEO} by {TIME}")
HALVE_VIDEO = rf"{VIDEO} yari(?:ya|sina) (?:indir|dusur|kisalt){ASK}|(?:cut|shorten) {VIDEO} (?:in|to|by) half"
TRIM_SCENE_BY = (rf"(.*{SCENE}) {TIME} (?:kisalt|kirp|kes){ASK}",
                 rf"(?:trim|shorten|cut) (.*{SCENE}(?: #?\d+)?) by {TIME}")
MOVE_NEXT_TO = (rf"(.+? {SCENE}|{SCENE} #?\d+) (.+ {SCENE}|{SCENE} #?\d+) "
                rf"(onune|oncesine|once|onceye|arkasina|sonrasina|sonra|sonraya|ardina) (?:al|tasi|koy|getir){ASK}",
                rf"(?:move|put) (.*{SCENE}.*) (before|after) (.*{SCENE}.*)")
EFFECT_WORDS = (  # spoken names of EFFECTS, the first match wins. No open endings: -madan, -masiz negate
    ("punch_in", r"yakinlas(?:tir|tirma|ma)?|zoom(?: in)?"), ("bw_dramatic", r"siyah[ -]?beyaz|black (?:and|&) white"),
    ("voice_distort", r"bozuk ses|ses bozma|distorted voice|voice distortion"),
    ("cat_like", r"(?:begen(?:me|i)? |kedi )?pati(?:si)?|begen(?:me|i)? dugmesi|begeni?|like(?: paw| button)?"),
    ("cat_walk", r"kedi(?: gecisi)?|cat(?: walk(?:ing)?)?"))
VOICE_OFF = rf"(.*{SCENE}) (ses)(?:i|ini)? boz{ASK}"
EFFECT_ON = (rf"(.*{SCENE}) (.+?)(?: efekt[iu]?(?:n[iu])?)? (?:ekle|koy|yap|uygula|ver){ASK}",
             rf"(.*{SCENE}) ((?:yakinlas|zoom )(?=tir|yap)|siyah[ -]?beyaz)(?:tir{ASK}|yap{ASK}| olsun)?",
             VOICE_OFF, rf"make (.*{SCENE}.*?) (black (?:and|&) white)")
EFFECT_ON_EN = rf"(?:add|put) (.+?)(?: effect)? (?:to|on) (.*{SCENE}.*)"
EFFECT_OFF = rf"(.*{SCENE}) (?:(.+?) )?(efekt\w*|yazi\w*|basli[gk]\w*|(?:fiyat )?etiket\w*) (?:kaldir|sil|cikar|kapat){ASK}"
EFFECT_OFF_EN = rf"(?:remove|delete) (?:(.+?) )?(effects?|title|text|price tag) (?:(?:from|of) )?(.*{SCENE}.*)"
CAPTION = (rf"(.*{SCENE}) (?:(fiyat )?(?:etiket|baslik|basli[gk]|yazi|diye)\w* )?(?:ekle|yaz|koy|yapistir){ASK}",
           rf"(?:add|write|put) (?:(price )?(?:title|text|tag) )?(?:to|on) (.*{SCENE}.*)")
# Scenes named by what they are, not by a number or a tag
SILENT = rf"(?:konusmasiz|sessiz|konusmadigi\w+) {SCENE}|(?:silent|speechless) {SCENE}|{SCENE} without (?:talking|speech|words)"
REPEATED = rf"(?:tekrar eden|tekrarla(?:nan|yan)|tekrar|yinelenen|ayni) {SCENE}|(?:duplicate|repeat(?:ed|ing)) {SCENE}"
BY_LENGTH = (rf"{NUM} ?{UNIT}d[ae]n (?:daha )?(kisa|uzun) {SCENE}",
             rf"{SCENE} (?:that are )?(shorter|longer) than {NUM} ?{UNIT}")
BY_WORDS = (rf"icinde (.+?) (?:kelimesi|sozu|(?:kelimesi |sozu )?gecen) {SCENE}", rf"(.+?)(?:[td][ae]n) bahsettigi\w+ {SCENE}",
            rf"(.+) (?:dedigi|soyledigi)\w+ {SCENE}",
            rf"{SCENE} (?:where|in which) (?:i|we) (?:say|said|mention|mentioned|talk about|talked about) (.+)")
ELSEWHERE = (  # understood, but another control does it
    (rf".*{SCENE} (?:ikiye |ortadan )?bol{ASK}|split .*{SCENE}.*",
     ("Bölmek için videoyu o sahneye getir, oynatıcının altındaki “İnce Ayar”a bas ve “Kes & Böl” bölümünü kullan",
      "To split a scene, go to it in the video, press “Fine-Tune” under the player and use “Cut & Split”")),
    (rf".*{SCENE} (?:{TIME} |biraz |daha )*uzat{ASK}|make (.*{SCENE}.*) longer|(?:extend|lengthen) .*{SCENE}.*",
     ("Uzatmak için videoyu o sahneye getir, oynatıcının altındaki “İnce Ayar”a bas ve başlangıcı ya da bitişi kaydır",
      "To make a scene longer, go to it in the video, press “Fine-Tune” under the player and move its start or end")),
    (rf"(?:{VIDEO} |videoya )?alt ?yazi\w* (?:ekle|koy|olustur|indir|al|ver){ASK}|(?:add|make|create|download) (?:the )?(?:subtitles|captions)",
     ("YouTube altyazı dosyası, sayfanın altındaki “YouTube Yayın Paketi” bölümünde",
      "The subtitle file for YouTube is in the YouTube Publish Kit at the bottom of the page")),
    (rf"(?:{VIDEO} )?(?:4k |son hal\w* )?(?:cikti\w* |olarak )?(?:indir|disa aktar|kaydet|al){ASK}|(?:export|download|save) (?:the )?(?:video|4k.*)",
     ("Son video için oynatıcının altındaki “4K Final Render Al” ve “İndir” düğmelerini kullan",
      "Use “Render 4K Final” and “Download” under the player for the finished video")),
    (rf"(?:.*{SCENE}|{VIDEO}) (?:biraz |daha )*(?:hizlandir|yavaslat){ASK}|(?:speed up|slow down) .+",
     ("Hız değiştirme bu uygulamada yok; sahneyi kısaltmayı deneyebilirsin",
      "Changing the speed is not possible in this app; you can shorten the scene instead")),
    (rf"(?:son \w+ )?geri al{ASK}|undo(?: \w+)*",
     ("Yalnız son değişiklik için sahnelerin altındaki “Son Değişikliği Geri Al”, hepsi için “Önceki Plana Dön” "
      "düğmesini kullan",
      "Use “Undo Last Change” under the scenes for the last change only, “Restore Previous Plan” for all of them")),
    (rf"(?:arka plan |fon )?muzi\w*(?: sesi\w*| seviyesi\w*)? (?:biraz |daha )*(?:kapat|kis|ac|yukselt|azalt|artir|dusur|kaldir|cikar|sil){ASK}"
     r"|(?:turn|switch) (?:the )?music (?:off|down|up)|(?:lower|raise|mute|remove) the music",
     ("Müzik için sağ üstteki Ayarlar'da “Müzik seviyesi” ve “Konuşmada müzik” seçeneklerini kullan; "
      "manzara sahnelerindeki müzik kısılır ama tamamen kapanmaz",
      "Use “Music volume” and “Music during speech” in Settings (top right) for the music; "
      "music over scenery gets quieter but is never fully off")),
    (rf"(?:{VIDEO} |videonun )?renk\w* (?:daha |biraz )*\w+ ?(?:yap|olsun){ASK}|make (?:the )?colou?rs \w+",
     ("Renkler için videonun altındaki “Renk görünümü” menüsünü kullan",
      "Use the “Colour look” menu under the video for colours")))
ACTIONS = (  # the first match wins; group 1 = which scenes
    ("start", rf"(.+?) (?:en )?(?:one|basa|basina) (?:al|tasi|getir|koy|cikar){ASK}"),
    ("start", r"(?:move|bring|put) (.+) (?:to|at) the (?:very )?(?:front|start|beginning)(?: of the video)?"),
    ("end", rf"(.+?) (?:en )?(?:sona|sonuna) (?:al|tasi|getir|koy|at|birak){ASK}"),
    ("end", r"(?:move|put) (.+) (?:to|at) the (?:very )?end(?: of the video)?"),
    ("swap", rf"(.*{SCENE})(?: (.+) ile)? degistir{ASK}"),
    ("swap", rf"(?:swap|replace|change) (.*?{SCENE}(?: #?\d+)?)(?: (?:with|for) (.+))?"),
    ("remove", rf"(.+) (?:sil|cikar|cikart|kaldir|at){ASK}"),
    ("remove", r"(?:remove|delete|drop|cut out|take out|cut) (.+)"),
    ("shorten", rf"(.+) kisalt{ASK}"),
    ("shorten", r"(?:shorten|trim) (.+?)(?: a (?:bit|little))?"),
)


def _fold(text):
    """Lower case without accents: İ, I, ı and i become one letter, so "GÜN BATIMI", "gün batımı"
    and "gun batimi" are equal whatever the keyboard (or a decomposed macOS string) sends."""
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c))
    return text.casefold().replace("ı", "i")


def _seconds(*groups):
    """(value, unit, value, unit) of a TIME match -> seconds."""
    total = 0.0
    for value, unit in (groups[:2], groups[2:]):
        if value:
            n = {"yarim": 0.5, "half a": 0.5, "bir bucuk": 1.5}.get(value) or CARDINALS.get(value) or (
                float(value.split()[0].replace(",", ".")) + 0.5 * value.endswith("bucuk"))
            total += n * (60 if unit[0] in "dm" else 1)
    return total


def _scene_numbers(subject, count):
    """Scene numbers named by the subject ("#3 ve #5 sahneyi", "ilk 2 sahne", "scenes 3-5");
    None when it does not name scenes by number."""
    s = re.sub(r"#?(\d+) (?:ile|ve|and) #?(\d+) aras\w+", r"#\1-#\2", subject)
    s = re.sub(r"#?(\d+)[td][ae]n #?(\d+)y?[ae] kadar", r"#\1-#\2", s)
    s = re.sub(r"(\d) to (#?\d)", r"\1-\2", re.sub(r" (?:ve|and) ", " ", s))
    m = re.fullmatch(rf"sondan #(\d{{1,4}}) {SCENE}", s)
    if m:
        return [count - int(m[1]) + 1]
    if re.match(r"(?:scene|shot|clip) #?\d+ to ", subject):
        return None  # "cut scene 5 to 3": three seconds?
    s = re.sub(r"^sondan ", "son ", s)  # without a dot: that many
    m = re.fullmatch(rf"(ilk|first|son|last)(?: (\d{{1,4}}|{'|'.join(CARDINALS)}))? {SCENE}", s)
    if m:
        n = int(CARDINALS.get(m[2]) or m[2] or 1)
        return list(range(1, n + 1)) if m[1] in ("ilk", "first") else list(range(count - n + 1, count + 1))
    words = re.sub(rf"^{SCENE} | {SCENE}$", "", s, count=1).replace(",", " ").split()
    spans = [re.fullmatch(r"#?(\d{1,4})(?:-#?(\d{1,4}))?", w) for w in words]
    if not words or not all(spans) or words == s.split():
        return None
    if not re.match(SCENE, s) and "#" not in words[-1]:
        return None  # "3 sahne sil" = any three scenes, not "3. sahne"
    ends = [sorted((int(m[1]), int(m[2] or m[1]))) for m in spans]  # "5-3" = 3-5
    return list(dict.fromkeys(n for a, b in ends for n in range(a, b + 1)))


def _topic_words(subject, ctx):
    """Every word of the topics named by a subject such as "tekne ve plaj sahnelerini", or None
    unless each part is exactly one known topic or tag (a half-understood request is the AI's)."""
    if not re.search(rf"\b{SCENE}\b", subject):
        return None
    tags = {_fold(t).replace("_", " ") for c in ctx["clips"].values() for t in c.get("tags", [])}
    topics = [{k, *v} for k, v in TOPICS.items()] + [{t} for t in tags if t] + [
        {_fold(w) for w in [k, *(v if isinstance(v, list) else [])]}
        for k, v in (ctx["cfg"].get("topic_keywords") or {}).items()]
    out = set()
    for phrase in re.split(r"\b(?:ve|and)\b", re.sub(rf"\b{SCENE}\b", " ", subject)):
        phrase, hits = " ".join(phrase.split()), set()
        for words in topics:
            # yemek -> yemegi, kitap -> kitabi: the last consonant may soften. Short words take no
            # endings: ay (moon) is not ayna (mirror), cat is not cati (roof).
            if any(re.fullmatch(re.escape(w[:-1]) + {"k": "[kg]", "p": "[pb]"}.get(w[-1], re.escape(w[-1]))
                                + (ENDING if len(w) > 3 else "s?"), phrase) for w in words if w):
                hits |= words
        if not hits:
            return None
        out |= hits
    return out


def _has_topic(tags, words):
    """A tag names the topic when it contains one of its words as a whole word (night_market)."""
    texts = [f" {_fold(t).replace('_', ' ')} " for t in tags or []]
    return any(f" {w}{end} " in t for t in texts for w in words for end in ("", "s"))


def _spans(s, count):
    """"#5 sahneden sonrasini sil" -> "#6-#9 sahneleri sil": everything after, before or between."""
    rest = r"(?:si|sini|ki (?:her seyi|(?:(?:tum|butun) )?(?:sahneler|klipler)i?))"
    thing = r"(?:everything|(?:all )?(?:the )?(?:other )?(?:scenes|clips))"
    s = re.sub(rf"#(\d+) {SCENE}(?<=[dt][ae]n) sonra{rest}", lambda m: f"#{int(m[1]) + 1}-#{max(count, int(m[1]) + 1)} sahneleri", s)
    s = re.sub(rf"#(\d+) {SCENE}(?<=[dt][ae]n) once{rest}", lambda m: f"#1-#{int(m[1]) - 1} sahneleri", s)
    s = re.sub(rf"{thing} after {SCENE} #?(\d+)", lambda m: f"scenes {int(m[1]) + 1}-{max(count, int(m[1]) + 1)}", s)
    s = re.sub(rf"{thing} before {SCENE} #?(\d+)", lambda m: f"scenes 1-{int(m[1]) - 1}", s)
    s = re.sub(rf"#(\d+) {SCENE}(?<=[dt][ae]n) #(\d+) {SCENE}(?<=y[ae]) kadar(?: olan)?(?: {SCENE})?", r"#\1-#\2 sahneleri", s)
    return re.sub(rf"#?(\d+)(?: ile | ve | ?- ?)#?(\d+) aras(?:i|ini|indaki(?:leri)?)(?: {SCENE})?(?= )", r"#\1-#\2 sahneleri", s)


def _named_scenes(subject, plan):
    """Scenes a subject names by number, or None."""
    story = _story(plan)
    numbers = _scene_numbers(" ".join(w for w in subject.split() if w not in FILLER), len(story))
    if numbers is None:
        return None
    if not numbers or min(numbers) < 1 or max(numbers) > len(story):
        raise EditError(f"Videoda {len(story)} sahne var (intro/outro hariç)",
                        f"The video has {len(story)} scenes (intro/outro not counted)")
    return [story[n - 1] for n in numbers]


def _chapter(s, plan):
    """"#2 bolumu sil" -> ("#4-#7 sahneleri sil", every scene); "#2 bolumdeki X sahnelerini sil" ->
    ("X sahnelerini sil", the scenes of that chapter). None when no chapter is named that way."""
    tr, en = r"(?:#(\d+)|(ilk|son)) bolum", r"(?:the )?(?:chapter #?(\d+)|#(\d+) chapter|(first|last) chapter)"
    whole = re.fullmatch(rf"{tr}(?:u|unu|un (?:tamamini|hepsini)) ((?:sil|cikar|cikart|kaldir|at|kisalt){ASK})", s)
    whole_en = re.fullmatch(rf"(remove|delete|drop|cut out|take out|cut|shorten|trim) {en}", s)
    inside = re.fullmatch(rf"{tr}deki (.+)", s)
    inside_en = re.fullmatch(rf"(.+) (?:in|from|of) {en}", s)
    m = whole or whole_en or inside or inside_en
    if not m:
        return None
    rest, named = (m[3], m.groups()[:2]) if whole or inside else (m[1], m.groups()[1:])
    chapters, name = plan["chapters"], next(filter(None, named))
    edge = {"ilk": 0, "first": 0, "son": -1, "last": -1}.get(name)
    found = chapters[edge:][:1] if edge is not None else [
        c for i, c in enumerate(chapters, 1) if c.get("chapter_id", i) == int(name)]
    if not found:
        raise EditError(f"Videoda {len(chapters)} bölüm var", f"The video has {len(chapters)} chapter(s)")
    story, part = _story(plan), [x for x in found[0]["scenes"] if not _is_locked(x)]
    if not part:
        raise EditError("Bu bölümde yalnız intro/outro var", "This chapter only has the intro/outro")
    if inside or inside_en:
        return rest, part
    ids = [x["scene_id"] for x in story]
    first, last = ids.index(part[0]["scene_id"]) + 1, ids.index(part[-1]["scene_id"]) + 1
    return (f"#{first}-#{last} sahneleri {rest}" if whole else f"{rest} scenes {first}-{last}"), story


def _line_up(ids, to, target):
    """Moves that put the scenes next to the target, in the given order."""
    return [{"op": "move", "scene_id": ids[0], "to": to, "target_scene_id": target}] + [
        {"op": "move", "scene_id": b, "to": "after", "target_scene_id": a} for a, b in zip(ids, ids[1:])]


def _words(text):
    return f" {' '.join(re.sub(r'[^a-z0-9]+', ' ', _fold(text)).split())} "


def _spoken(sc, ctx):
    return _words(" ".join(str(g.get("text", "")) for g in (ctx["clips"].get(sc["clip_id"]) or {}).get(
        "transcript_segments", []) if sc["start"] < (g["start"] + g["end"]) / 2 < sc["end"]))


def _scenes_by_kind(subject, story, ctx):
    """(scenes, length limit or None) of "the silent scenes", "scenes shorter than 3 seconds", "the
    scenes where I say Phuket"; None when the subject is not of that sort."""
    if re.fullmatch(SILENT, subject):
        return [x for x in story if x.get("role") != "a_roll"], None
    if re.fullmatch(REPEATED, subject):  # footage that an earlier scene already showed
        return [x for i, x in enumerate(story) if any(
            o["clip_id"] == x["clip_id"] and min(o["end"], x["end"]) - max(o["start"], x["start"])
            > _length(x) / 2 for o in story[:i])], None
    m = re.fullmatch(rf"(en uzun|en kisa|longest|shortest)(?: (\d{{1,3}}|{'|'.join(CARDINALS)}))? {SCENE}", subject)
    if m:
        by_length = sorted(story, key=_length, reverse=m[1] in ("en uzun", "longest"))
        return by_length[:int(CARDINALS.get(m[2]) or m[2] or 1)], None
    for n, rx in enumerate(BY_LENGTH):
        m = re.fullmatch(rx, subject)
        if m:
            word, value, unit = (m[1], m[2], m[3]) if n else (m[3], m[1], m[2])
            limit = _seconds(value, unit, None, None)
            shorter = word in ("kisa", "shorter")
            return [x for x in story if (_length(x) < limit if shorter else _length(x) > limit)], limit
    for rx in BY_WORDS:
        m = re.fullmatch(rx, subject)
        if m:
            talks = [(x, _spoken(x, ctx)) for x in story if x.get("role") == "a_roll"]
            parts = re.split(r" (?:ve|veya|and|or) ", m[1])  # "X ve Y": either of them
            for phrases in ([m[1]], parts):
                # endings may follow (kopru -> koprude), but not a short word: Bali is not balik
                found = [[x for x, said in talks if p and re.search(
                    f" {re.escape(p)}{ENDING.split('$)', 1)[1] if len(p) > 3 else ''} ", said)]
                    for p in (_words(p).strip() for p in phrases)]
                if any(found):
                    break
            if len(parts) > 1 and not all(found) and re.search(r" (?:ve|and) ", m[1]):
                return None, None  # "X and not Y", "X and shorten scene 1": something else is meant
            return [x for x, _ in talks if any(x in f for f in found)], None
    return None


def _swap_places(plan, scenes, ctx):
    ids = [x["scene_id"] for x in _story(plan)]
    a, b = sorted(ids.index(x["scene_id"]) for x in scenes)
    near = b - a == 1
    want = [*ids]
    want[a], want[b] = ids[b], ids[a]
    # the second way is for a scene that is alone in its chapter: that one cannot leave first
    for moves in (_line_up([ids[b]], "before", ids[a]) + ([] if near else _line_up([ids[a]], "after", ids[b - 1])),
                  _line_up([ids[a]], "after", ids[b]) + ([] if near else _line_up([ids[b]], "before", ids[a + 1]))):
        after, _, skipped = apply_patches(plan, moves, ctx)
        if not skipped and [x["scene_id"] for x in _story(after)] == want:
            return moves
    raise EditError("Bu iki sahnenin yeri değiştirilemiyor, çünkü bölümlerinde başka sahne yok",
                    "These two scenes cannot swap places: their chapters have no other scene")


def _parse_caption(text, plan):
    """'4. sahneye "Gece Pazarı" yaz', '4. sahneye başlık ekle: Gece Pazarı': the words to show keep
    their own spelling, only the rest of the sentence is folded."""
    m = re.search(r'["“”«]([^"“”«»]+)["“”»]', text)
    if m and any(re.fullmatch(rx, _fold(m[1])) for _, rx in EFFECT_WORDS) and not re.search(
            r"\b(?:baslik|basli[gk]|yaz|etiket|title|text|tag|write)", _fold(text[:m.start()] + text[m.end():])):
        return None  # add "zoom" to scene 5
    if not m:  # no quotes: it must be called a title, and must not go on with another request
        m = re.search(r":\s*(\S.*)$", text)
        if not m or re.search(rf"\b{SCENE}\b|\b(?:ve|and) .*\b(?:al|tasi|sil|yap|koy|kisalt|kaldir|ekle){ASK}$", _fold(m[1])) or not re.search(
                r"\b(?:baslik|basli[gk]|yaz|etiket|title|text|tag|write)", _fold(text[:m.start()])):
            return None
    s = _with_hashes(_plain(text[:m.start()] + " " + text[m.end():]))
    s = " ".join(w for w in s.split() if w not in FILLER)
    for n, rx in enumerate(CAPTION):
        c = re.fullmatch(rx, s)
        scenes = _named_scenes(c[2] if n else c[1], plan) if c else None
        if scenes:
            style = "price" if c[1 if n else 2] else "title"
            return [{"op": "set_caption", "scene_id": x["scene_id"], "text": m[1].strip(), "style": style}
                    for x in scenes]
    return None


def _parse_extras(s, plan, ctx):
    """Places, "shorter by", effects and titles of scenes named by number: patches or None."""
    s = " ".join(w for w in s.split() if w not in FILLER)
    effect_of = lambda words: next((e for e, rx in EFFECT_WORDS if re.fullmatch(rx, words or "")), None)
    for rx in TRIM_SCENE_BY:
        m = re.fullmatch(rx, s)
        scenes = _named_scenes(m[1], plan) if m else None
        if scenes:
            by, shortest = _seconds(*m.groups()[1:]), min(map(_length, scenes))
            if by >= shortest:
                raise EditError(f"Sahne zaten {shortest:.1f} saniye, bu kadar kısalamaz",
                                f"The scene is only {shortest:.1f} seconds long")
            return [{"op": "trim", "scene_id": x["scene_id"], "duration": round(_length(x) - by, 2)} for x in scenes]
    for n, rx in enumerate(MOVE_NEXT_TO):
        m = re.fullmatch(rx, s)
        if m:
            side, target = (m[2], m[3]) if n else (m[3], m[2])
            scenes, target = _named_scenes(m[1], plan), _named_scenes(target, plan)
            if scenes and target and len(target) == 1 and target[0] not in scenes:
                before = side.startswith(("on", "before"))
                return _line_up([x["scene_id"] for x in scenes], "before" if before else "after",
                                target[0]["scene_id"])
    m = re.fullmatch(rf"(.*{SCENE}) (?:yerini|yerlerini|sirasini) degistir{ASK}|swap (.*{SCENE}.*)", s)
    scenes = _named_scenes(m[1] or m[2], plan) if m else None
    if scenes and len(scenes) == 2:
        return _swap_places(plan, scenes, ctx)
    m, en = re.fullmatch(EFFECT_OFF, s), re.fullmatch(EFFECT_OFF_EN, s)
    if m or en:
        subject, words, what = (m[1], m[2], m[3]) if m else (en[3], en[1], en[2])
        scenes, effect = _named_scenes(subject, plan), effect_of(words)
        if scenes and not what.startswith("ef") and not words:
            return [{"op": "set_caption", "scene_id": x["scene_id"]} for x in scenes]
        if scenes and what.startswith("ef") and (effect or not words):
            return [{"op": "set_effect", "scene_id": x["scene_id"], "effect": e, "enabled": False}
                    for x in scenes for e in ([effect] if effect else x.get("effects") or [])]
    for rx in (*EFFECT_ON, EFFECT_ON_EN):
        m = re.fullmatch(rx, s)
        if m:
            subject, words = (m[2], m[1]) if rx == EFFECT_ON_EN else (m[1], m[2])
            effect, scenes = effect_of("bozuk ses" if rx == VOICE_OFF else words.strip()), _named_scenes(subject, plan)
            if effect and scenes:
                return [{"op": "set_effect", "scene_id": x["scene_id"], "effect": effect, "enabled": True}
                        for x in scenes]
    return None


def _plain(text):
    """A request folded, without politeness, quotes and double spaces."""
    s = re.sub(r"(\d)['’]y?[iu]\b", r"\1", _fold(text))  # "sahne 3'ü"
    s = re.sub(r"['’`\"“”]", "", s).strip(" .!?")
    s = re.sub(r"^(?:lutfen|please|can you|could you)\b,?|,? (?:lutfen|please)$", "", s).strip()
    s = re.sub(r"(\d\.)(?=[a-z])", r"\1 ", s)  # "3.sahneyi"
    return " ".join(re.sub(r",(?!\d)", " ve ", s).split())


def _with_hashes(s):
    """Every way to write a scene number ("3.", "3uncu", "3rd", "ucuncu", "third") becomes "#3"."""
    s = re.sub(r"(\d+)(?:\.(?!\d)|(?:[iu]?nc[iu]|st|nd|rd|th)\b)", r"#\1", s)
    s = re.sub(rf"\b({'|'.join(TENS)}) ?({'|'.join(w for w, n in ORDINALS.items() if n < 10 and w.endswith(('ci', 'cu')))})\b",
               lambda m: f"#{TENS[m[1]] + ORDINALS[m[2]]}", s)  # "on besinci"
    s = re.sub(r"#?(\d+) (?:ile|ve) #?(\d+) arasindaki (?=(?:sahne|klip)(?!l))",  # the one scene in between
               lambda m: f"#{int(m[1]) + 1} " if int(m[2]) - int(m[1]) == 2 else m[0], s)
    words = s.split()
    return " ".join(f"#{ORDINALS[w]}" if w in ORDINALS and not (w == "second" and prev[-1:].isdigit()) else w
                    for prev, w in zip([""] + words, words))  # "3 second" is a length


def parse_request(text, plan, ctx):
    """(patches, note) for a request that is understood completely, else None (ask the AI). The
    note is a [tr, en] remark or None. EditError: understood, but there is nothing to do."""
    found = _parse_caption(text, plan)
    if found:
        return found, None
    s = _plain(text)
    for rx, hint in ELSEWHERE:
        if re.fullmatch(rx, s) and not re.search(r" (?:ve|and) .*\b(?:sahne|scene)", s):  # not two requests
            raise EditError(*hint)
    for rx in SHORTEN_VIDEO:
        m = re.fullmatch(rx, s)
        if m:
            return _shorten_video(plan, _seconds(*m.groups()), ctx)
    for rx in SHORTEN_VIDEO_BY:
        m = re.fullmatch(rx, s)
        if m:
            return _shorten_video(plan, _total(plan) - _seconds(*m.groups()), ctx)
    if re.fullmatch(HALVE_VIDEO, s):
        return _shorten_video(plan, _total(plan) / 2, ctx)
    s, whole = _spans(_with_hashes(s), len(_story(plan))), _with_hashes(s)
    if re.search(r"\d[.,]\d+ (?:ile|ve) #?\d+ aras", whole) or s != whole and re.search(rf"{NUM} ?{UNIT}", s):
        return None  # "from 3 to 5 down to 10 seconds": together, or each of them?
    found = _parse_extras(s, plan, ctx)
    if found is not None:
        return found, None
    story = _story(plan)
    chapter = _chapter(s, plan)
    if chapter:
        s, story = chapter
    action = seconds = extra = None
    for rx in TRIM_SCENE:
        m = re.fullmatch(rx, s)
        if m and not action:
            action, subject, seconds = "shorten", m[1], _seconds(*m.groups()[1:])
    for name, rx in ACTIONS:
        m = None if action else re.fullmatch(rx, s)
        if m:
            action, subject, extra = name, m[1], m[2] if name == "swap" else None
    if chapter and action in ("start", "end"):  # of the chapter, or of the video?
        return None
    if not action or action not in ("shorten", "swap") and re.search(r"\bbiraz\b", s):  # a little earlier: how far?
        return None
    without_filler = lambda x: " ".join(w for w in x.split() if w not in FILLER)
    says = re.fullmatch(BY_WORDS[0], subject)  # needs its "gecen": "icinde tekne olan" is about the picture
    subject, story, note, cutaways = says[0] if says else without_filler(subject), story, None, []
    numbers = _scene_numbers(subject, len(story))
    if numbers is not None:
        if len(story) < len(_story(plan)):  # "the 3rd scene of chapter 2": numbers run through the video
            return None
        if not numbers or min(numbers) < 1 or max(numbers) > len(story):
            raise EditError(f"Videoda {len(story)} sahne var (intro/outro hariç)",
                            f"The video has {len(story)} scenes (intro/outro not counted)")
        scenes = [story[n - 1] for n in numbers]
    elif action != "swap" and (kind := _scenes_by_kind(subject, story, ctx)):
        scenes, limit = kind
        if scenes is None:
            return None
        if not scenes:
            raise EditError("Videoda buna uyan sahne yok", "No scene in the video fits that")
        seconds = seconds or limit
    else:
        words = _topic_words(subject, ctx)
        if words is None or action == "swap" or re.search(
                r"[A-ZÇĞİÖŞÜ]\w+['’]|(?<=\w )Deniz|\b[Dd]enizin sahne", text):  # Deniz is also a name
            return None
        talks = [x for x in story if x.get("role") == "a_roll"]
        scenes = [x for x in story if x.get("role") != "a_roll" and _has_topic(x.get("tags"), words)]
        cutaways = [(x["scene_id"], o["clip_id"]) for x in talks for o in x.get("overlays") or []
                    if _has_topic(o.get("tags"), words)]
        talks = [x for x in talks if _has_topic(x.get("tags"), words)]
        if not scenes and not cutaways:
            # only conversations carry the tag: offer those, but the closing beat stays last
            scenes = [x for x in talks if action not in ("start", "end") or not x.get("final_beat")]
            note = [f"Bu etiket yalnız konuşmalı sahnelerde var ({len(scenes)} sahne); konuşma da etkilenir",
                    f"Only talking scenes carry this tag ({len(scenes)}); their speech is affected too"]
        elif talks:  # tags describe the whole clip: do not throw away speech because of them
            note = ["Aynı etiketi taşıyan konuşmalı sahnelere dokunulmadı; istersen numarasıyla söyle",
                    "Talking scenes with the same tag were left alone; name them by number if needed"]
        if not scenes and not cutaways:
            raise EditError("Videoda bu etiketi taşıyan uygun sahne yok",
                            "No suitable scene in the video has this tag")
        if not scenes and action != "remove":
            raise EditError("Bu görüntü yalnız konuşmaların üstünde geçiyor; tek başına taşınamaz ya da "
                            "kısaltılamaz", "This footage only appears over talking scenes; it cannot be "
                            "moved or shortened on its own")
    ids = [x["scene_id"] for x in scenes]
    if action == "remove":
        if len(ids) >= len(_story(plan)):
            raise EditError("Bu istek videodaki bütün sahneleri silerdi", "This would remove every scene")
        return [{"op": "remove_scene", "scene_id": i} for i in ids] + [
            {"op": "remove_cutaway", "scene_id": i, "clip_id": c} for i, c in dict.fromkeys(cutaways)], note
    if action == "shorten":
        return [{"op": "trim", "scene_id": x["scene_id"],
                 "duration": round(seconds or _length(x) * SHORTEN_TO, 2)} for x in scenes], note
    if action == "swap":
        words = _topic_words(f"{without_filler(extra)} sahne", ctx) if extra else set()
        if words is None or len(ids) != 1:
            return None
        options = swap_options(plan, *_locate(plan, ids[0]), ctx, limit=None)["options"]
        pick = next((o for o in options if not words or _has_topic(o["tags"], words)), None)
        if not pick:
            raise EditError("Uygun, kullanılmamış başka görüntü yok", "No other unused footage fits")
        return [{"op": "swap_clip", "scene_id": ids[0], "clip_id": pick["clip_id"],
                 "start": pick["start"]}], None
    # a group keeps its own order: one scene goes to the edge, the others line up behind it
    ids, side = (ids, "after") if action == "start" else (ids[::-1], "before")
    return [{"op": "move", "scene_id": ids[0], "to": action}] + [
        {"op": "move", "scene_id": b, "to": side, "target_scene_id": a} for a, b in zip(ids, ids[1:])], note


# ---------------------------------------------------------------- proposal -----------------
def plan_summary(plan, ctx):
    """What the AI sees: scene ids, roles, lengths and tags. No video, transcript or file name."""
    n, chapters = 0, []
    for ch in plan.get("chapters", []):
        scenes = []
        for s in ch.get("scenes", []):
            if _is_locked(s):
                continue
            n += 1
            item = {"n": n, "id": s["scene_id"], "role": s.get("role"), "sec": round(_length(s), 1),
                    "tags": s.get("tags", [])}
            if s.get("overlays"):
                item["cutaways"] = [{"clip_id": o["clip_id"], "tags": o.get("tags", [])}
                                    for o in s["overlays"]]
            if s.get("effects"):
                item["effects"] = s["effects"]
            scenes.append(item)
        chapters.append({"title": ch.get("title", ""), "scenes": scenes})
    counts = Counter(t for c in ctx["pool"].values() for t in _subject_tags(c.get("tags")))
    return {"total_sec": round(_total(plan), 1), "chapters": chapters, "footage_tags": dict(counts)}


def propose(text, plan, ctx, get_provider, language="tr"):
    """Turn a request into checked changes without touching the plan. get_provider() is only
    called (and may raise, e.g. without an API key) when the request is not understood locally."""
    source, note = "local", None
    try:
        found = parse_request(text, plan, ctx)
    except EditError as e:
        found = [], e.text
    if found is None:
        source = "ai"
        answer = get_provider().suggest_revision(text, plan_summary(plan, ctx), language)
        found = answer["patches"], [answer["reply"]] * 2 if answer["reply"] else None
    patches, note = found
    after, changes, skipped = apply_patches(plan, patches, ctx)
    if not changes and not note:
        note = ["Değişecek bir şey çıkmadı", "Nothing to change"]
    return {"source": source, "changes": changes, "note": note,
            "skipped": [s for s in skipped if not s["unchanged"]],
            "before_sec": round(_total(plan), 1), "after_sec": round(_total(after), 1)}
