"""revision_agent: small edits of an existing edit_plan.json ("swap by tag").

Pure functions on an already loaded plan: nothing here reads or writes files (ui_server owns the
plan file, its backup and Undo). Texts for the screen are [tr, en] pairs, like the UI strings.
"""
import math
from collections import Counter
from pathlib import Path

from .ai_director import (MUTE_TAGS, SHAKY_FLAGS, SKIP_FLAGS, _cfg, _overlay_chains, _pool_window,
                          _usable_speech, _used)

SETTINGS_SCHEMA = {}        # nothing to configure: floors and topic_keywords come from ai_director
LOCKED_ROLES = ("intro", "outro")
PRIVACY_TAGS = ("child_visible", "plate_visible")  # warnings, not subjects: never offered as tags
MAX_OPTIONS = 24            # swap candidates returned per request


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
