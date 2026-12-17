"""The plan of a music video without talking (modes with a "montage" section, e.g. rides and scenery).

A clip tagged "motorcycle" can be a hotel room for half of its length, so the AI looks at small frames of
every clip once (montage_notes.json) and says what each moment shows. Plain code does the rest: the best
moments, every clip in one visit and in filming order, day before sunset before night. More footage gives a
longer video, up to the minutes of the mode; a long one has several parts, each with its own song.
"""
import json
import os
from pathlib import Path

NOTES_VERSION = 1
EVERY_S = 6.0            # one look per this many seconds
FRAMES_PER_CLIP = 40
FRAMES_PER_CALL = 80
SHOT_S = 5.0
SHOT_GAP_S = 3.0         # two shots of one clip never touch
SHOTS_PER_CLIP = (6, 12) # a long ride may show more, but one road never takes over
CLIP_S_PER_SHOT = 30.0   # one more shot for every this many seconds of a clip
PART_S = 150.0           # a part is about this long: the length of a song
GOOD = 3                 # of 5
DEFAULT_MINUTES = (2, 15)
LIGHTS = ("day", "sunset", "night")
SHOWS = ("wanted", "scenery", "other")

SCHEMA = {"type": "object", "required": ["frames"], "properties": {"frames": {"type": "array", "items": {
    "type": "object", "required": ["n", "shows", "light", "quality"], "properties": {
        "n": {"type": "integer"}, "shows": {"type": "string", "enum": list(SHOWS)},
        "light": {"type": "string", "enum": list(LIGHTS)}, "quality": {"type": "integer"}}}}}}

PROMPT = """These are {count} frames of travel clips, numbered 1 to {count}. They are for a
music video without talking about: {subject}. Judge every frame and return one entry for each number.
- shows: "wanted" = {subject}, filmed while it happens. "scenery" = a wide, beautiful view (open sea, beach, sunset, mountains).
  "other" = everything else: rooms, hotels, shops, walking, parking places, traffic cones, a tree or a wall close by,
  a face or a hand that fills the picture.
- light: "day", "sunset" or "night".
- quality, 1 to 5. Use the whole scale: 5 = the few best, a postcard or pure joy of riding. 4 = beautiful and clear, with
  depth. 3 = fine. 2 = dull, or partly blocked by hair, a helmet or a finger. 1 = blurred, blocked or almost black."""


def minutes(mode):
    """(least, most) minutes a montage mode asks for."""
    try:
        lo, hi = (float(x) for x in mode["montage"]["total_minutes"])
        return (lo, hi) if 0 < lo <= hi else DEFAULT_MINUTES
    except (KeyError, TypeError, ValueError):
        return DEFAULT_MINUTES


def _load(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data["clips"] if data.get("version") == NOTES_VERSION else {}
    except (OSError, ValueError, KeyError, AttributeError):
        return {}


def _save(path, notes):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"version": NOTES_VERSION, "clips": notes}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def look(provider, index, cids, subject, workspace):
    """{clip id: [{"t", "shows", "light", "quality"}]}. Every clip is looked at once per subject."""
    from blocks.media_tagger import _frames
    from google.genai import types
    path = Path(workspace) / "montage_notes.json"
    notes = _load(path)
    key = lambda cid: f"{cid}|{index['clips'][cid].get('sig', '')}|{subject}"
    todo = [cid for cid in cids if key(cid) not in notes]
    batch = []

    def ask():
        shots, parts = [jpg for _, fr in batch for _, jpg in fr], []
        for n, jpg in enumerate(shots, 1):   # without its number next to it the AI loses count
            parts += [f"Frame {n}:", types.Part.from_bytes(data=jpg, mime_type="image/jpeg")]
        print(f"[montage_planner] looking at {len(shots)} moments of {len(batch)} clip(s)")
        data, _ = provider.ask_json([*parts, PROMPT.format(count=len(shots), subject=subject)], SCHEMA, low_res=True)
        said = {f.get("n"): f for f in data.get("frames") or [] if isinstance(f, dict)}
        if len(said) < len(shots) / 2:
            raise RuntimeError("the AI judged too few moments")
        n = 0
        for cid, frames in batch:
            out = []
            for t, _ in frames:
                n += 1
                f = said.get(n) or {}
                if f.get("shows") in SHOWS and f.get("light") in LIGHTS and isinstance(f.get("quality"), int):
                    out.append({"t": round(t, 2), "shows": f["shows"], "light": f["light"], "quality": f["quality"]})
            notes[key(cid)] = out
        _save(path, notes)
        batch.clear()

    for cid in todo:
        c = index["clips"][cid]
        frames = _frames(c.get("proxy_path") or "", c["duration"], EVERY_S, FRAMES_PER_CLIP)
        if not frames:
            continue
        if batch and sum(len(f) for _, f in batch) + len(frames) > FRAMES_PER_CALL:
            ask()
        batch.append((cid, frames))
    if batch:
        ask()
    return {cid: notes[key(cid)] for cid in cids if key(cid) in notes}


def guess(index, cids):
    """The same notes without AI: every moment is worth the same, night is known from the tags."""
    out = {}
    for cid in cids:
        c = index["clips"][cid]
        tags = {str(t).lstrip("#") for t in c.get("tags", [])}
        light = "night" if "night" in tags else "sunset" if "sunset" in tags else "day"
        n = max(1, min(FRAMES_PER_CLIP, int(c["duration"] / EVERY_S)))
        out[cid] = [{"t": c["duration"] * (i + 0.5) / n, "shows": "wanted", "light": light, "quality": GOOD}
                    for i in range(n)]
    return out


def choose(index, notes, order, most_s):
    """Scenes of at most `most_s` seconds. order = clip ids in filming order."""
    per_clip = {}
    for cid in order:
        dur, picked = index["clips"][cid]["duration"], []
        good = [m for m in notes.get(cid, []) if m["shows"] != "other" and m["quality"] >= GOOD]
        least, most = SHOTS_PER_CLIP
        limit = int(min(most, max(least, dur / CLIP_S_PER_SHOT)))
        if not good:   # the AI was strict with this clip: a short look at its best riding is still worth it
            good, limit = [m for m in notes.get(cid, []) if m["shows"] == "wanted" and m["quality"] == GOOD - 1], 2
        if not good or dur < 2.5:
            continue
        length = min(SHOT_S, dur)
        best = sorted(good, key=lambda m: (-m["quality"], m["shows"] != "wanted", abs(m["t"] - dur / 2)))
        views = [m for m in best if m["shows"] == "scenery" and m["quality"] > GOOD]
        for m in [*best[:1], *views, *best]:
            if m in views and sum(p["shows"] == "scenery" for p in picked) >= limit // 3:
                continue
            start = min(max(0.0, m["t"] - length / 2), dur - length)
            if all(abs(start - p["start"]) >= length + SHOT_GAP_S for p in picked):
                picked.append({"start": start, "end": start + length, "light": m["light"], "quality": m["quality"],
                               "shows": m["shows"]})
            if len(picked) == limit:
                break
        per_clip[cid] = picked
    # One shot per clip and round, so a folder with many clips shows many places.
    taken, total = {cid: [] for cid in per_clip}, 0.0
    for i in range(SHOTS_PER_CLIP[1]):
        for cid, shots in sorted(per_clip.items(), key=lambda x: -x[1][i]["quality"] if i < len(x[1]) else 0):
            if i < len(shots) and total + shots[i]["end"] - shots[i]["start"] <= most_s:
                taken[cid].append(shots[i])
                total += shots[i]["end"] - shots[i]["start"]
    visits = []
    for n, cid in enumerate(order):
        for light in LIGHTS:   # a clip that runs into the evening is shown in both parts
            shots = sorted((s for s in taken.get(cid, []) if s["light"] == light), key=lambda s: s["start"])
            if shots:
                visits.append((LIGHTS.index(light), n, cid, shots))
    return [{"clip_id": cid, "start": round(s["start"], 2), "end": round(s["end"], 2), "role": "b_roll",
             "tags": index["clips"][cid].get("tags", []), "reason": f"{s['shows']}, {s['light']}"}
            for _, _, cid, shots in sorted(visits, key=lambda v: v[:2]) for s in shots]


def parts(scenes):
    """Scenes cut into parts of about PART_S, never in the middle of a clip's visit."""
    visits = []
    for s in scenes:
        if not visits or visits[-1][-1]["clip_id"] != s["clip_id"]:
            visits.append([])
        visits[-1].append(s)
    secs = lambda group: sum(s["end"] - s["start"] for s in group)
    count = max(1, round(secs(scenes) / PART_S))
    out, done, goal = [[]], 0.0, secs(scenes) / count
    for v in visits:
        if out[-1] and len(out) < count and done + secs(v) / 2 > goal * len(out):
            out.append([])
        out[-1] += v
        done += secs(v)
    return out


def plan(provider, index, order, mode, workspace):
    """Raw plan for ai_director. provider None: without AI."""
    subject = str((mode.get("montage") or {}).get("subject") or ", ".join(mode.get("preferred_tags") or ["travel"]))
    notes = look(provider, index, order, subject, workspace) if provider else guess(index, order)
    scenes = choose(index, notes, order, minutes(mode)[1] * 60)
    if not scenes:
        raise RuntimeError("no fitting moments were found in the footage")
    print(f"[montage_planner] {len(scenes)} shots of {len({s['clip_id'] for s in scenes})} clip(s), "
          f"{sum(s['end'] - s['start'] for s in scenes) / 60:.1f} min")
    groups = parts(scenes)
    return {"chapters": [{"title": (mode.get("title") or "Montage") if len(groups) == 1 else None, "scenes": g}
                         for g in groups]}
