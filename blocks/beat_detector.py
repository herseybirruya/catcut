"""beat_detector: picks a playlist of distinct, vibe-matched music tracks (one per chapter,
rotating, so consecutive chapters never share a track when 2+ exist) and writes their beats to
workspace/audio_plan.json ("tracks": [...]; top-level fields mirror the first track).

1. Vibe: votes from media_index.json tags (one vote per usable clip) + the active mode
   (`music_vibe`, `pacing`, `preferred_tags`) -> "energetic" | "upbeat" | "chill".
2. Source (settings["audio"]["music_source"]):
   - "api":    Jamendo REST search by vibe (JAMENDO_CLIENT_ID in .env), commercial-safe CC
               preferred, .mp3 cached in api_cache_folder. Falls back to the local folder.
   - "local":  local music_folder only; each track's BPM/energy is measured once with librosa
               (cached in workspace/music_analysis.json) and the closest match to the vibe wins.
   - "hybrid": the Jamendo pick competes with the local tracks on the same BPM/energy score.
3. Beats of every playlist track are detected (librosa, or a constant-tempo grid without it).
Attribution (artist, title, license URL) is saved in audio_plan.json. Zero LLM tokens.
"""
import json
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Auto-rendered by the UI settings drawer. Values are read from settings[<section>]
# (default section: "beat_detector").
SETTINGS_SCHEMA = {
    "enabled": {"type": "bool", "default": True, "label": "Pick a music track and detect beats"},
    "music_source": {"type": "choice", "options": ["api", "local", "hybrid"], "default": "hybrid",
                     "section": "audio",
                     "label": "Music source (Jamendo API, local folder, or best of both)"},
    "vibe": {"type": "choice", "options": ["auto", "energetic", "upbeat", "chill"],
             "default": "auto", "label": "Music vibe (auto = detect from tags + mode)"},
    "playlist_size": {"type": "number", "default": 3,
                      "label": "Max distinct tracks to rotate across chapters"},
    "api_cache_folder": {"type": "path", "default": "music/api_cache",
                         "label": "Download cache for API tracks (relative to project)"},
}
EXTS = {".mp3", ".wav", ".m4a"}
FALLBACK_BPM = 120.0
JAMENDO_URL = "https://api.jamendo.com/v3.0/tracks/"
API_TIMEOUT_S = 15
API_DURATION = (90, 600)       # seconds; long enough to loop smoothly under a chapter
MONTAGE_PLAYLIST = 6
PLAYLIST_SLACK = 0.6           # playlist tracks must score within this of the best match
API_BONUS = 0.1                # hybrid: small preference for the tag-matched API track
ANALYZE_OFFSET_S, ANALYZE_S = 20.0, 60.0   # analyze a representative minute, not the intro

# Vibe -> trigger tags (from media_tagger), Jamendo query, target tempo range and energy 0..1.
VIBES = {
    "energetic": {"tags": {"party", "night", "dance", "dancing", "club", "festival", "crowd",
                           "music", "concert", "nightlife", "dj", "lights", "celebration"},
                  "query": "electronic dance house", "speed": "high veryhigh",
                  "bpm": (118, 140), "energy": 0.75},
    "upbeat": {"tags": {"city", "street", "market", "food", "walk", "friends", "people", "fun",
                        "adventure", "vlog", "shopping", "cafe", "talking"},
               "query": "pop happy upbeat", "speed": "medium high",
               "bpm": (98, 120), "energy": 0.55},
    "chill": {"tags": {"motorcycle", "sunset", "scenic", "road", "ride", "nature", "sea",
                       "beach", "ocean", "mountain", "landscape", "travel", "calm", "forest",
                       "lake", "sand", "palm_trees", "sunrise"},
              "query": "chillout lounge ambient", "speed": "low medium",
              "bpm": (75, 100), "energy": 0.35},
}
DEFAULT_VIBE = "upbeat"
PACING_VIBE = {"chill": "chill", "calm": "chill", "fast": "energetic", "energetic": "energetic",
               "upbeat": "upbeat"}
SKIP_FLAGS = {"too_short", "pocket_shot"}
# CC NonCommercial / NoDerivatives are not sync-safe; ShareAlike would put the whole video under the same licence
RESTRICTED = ("-nc", "-nd", "-sa")


def _cfg(settings):
    return {k: settings.get(v.get("section", "beat_detector"), {}).get(k, v["default"])
            for k, v in SETTINGS_SCHEMA.items()}


def _ffprobe_duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, encoding="utf-8", errors="replace").stdout
    try:
        return float(out.strip())
    except ValueError:
        return 0.0


# ---------------------------------------------------------------- vibe ---------------------
def detect_vibe(index, mode, override="auto"):
    """Return (vibe, votes). Each usable clip votes for the vibe its tags match most."""
    if override in VIBES:
        return override, {override: 1.0}
    if mode.get("music_vibe") in VIBES:
        return mode["music_vibe"], {mode["music_vibe"]: 1.0}
    votes = dict.fromkeys(VIBES, 0.0)

    def vote(tags, weight):
        hits = {v: len(set(tags) & spec["tags"]) for v, spec in VIBES.items()}
        best = max(hits.values())
        winners = [v for v, h in hits.items() if h == best and h > 0]
        for v in winners:
            votes[v] += weight / len(winners)

    for c in index.get("clips", {}).values():
        if not SKIP_FLAGS & set(c.get("flags", [])):
            vote(c.get("tags", []), 1.0)
    vote(mode.get("preferred_tags", []), 2.0)
    if PACING_VIBE.get(mode.get("pacing")):
        votes[PACING_VIBE[mode["pacing"]]] += 1.0
    if not any(votes.values()):
        return DEFAULT_VIBE, votes
    return max(votes, key=votes.get), {k: round(v, 2) for k, v in votes.items()}


# ---------------------------------------------------------------- analysis -----------------
def _features(track):
    """Measure tempo + a 0..1 energy score (loudness, onset density, brightness)."""
    import librosa
    import numpy as np
    y, sr = librosa.load(str(track), sr=22050, mono=True, offset=ANALYZE_OFFSET_S,
                         duration=ANALYZE_S)
    if len(y) < sr * 5:  # short track: analyze from the start
        y, sr = librosa.load(str(track), sr=22050, mono=True, duration=ANALYZE_S)
    tempo, _ = librosa.beat.beat_track(y=y, sr=sr)
    onset_env = librosa.onset.onset_strength(y=y, sr=sr)
    onset_rate = len(librosa.onset.onset_detect(onset_envelope=onset_env, sr=sr)) / (len(y) / sr)
    rms_db = 20 * np.log10(float(librosa.feature.rms(y=y)[0].mean()) + 1e-9)
    centroid = float(librosa.feature.spectral_centroid(y=y, sr=sr)[0].mean())
    clip01 = lambda x: float(min(max(x, 0.0), 1.0))
    energy = (clip01((rms_db + 30) / 20) + clip01((onset_rate - 2) / 3.5)
              + clip01((centroid - 600) / 2400)) / 3
    return {"bpm": round(float(np.atleast_1d(tempo)[0]), 1), "energy": round(energy, 3)}


def _key(track):
    st = track.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def _load_cache(workspace):
    try:
        return json.loads((Path(workspace) / "music_analysis.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_cache(workspace, cache):
    (Path(workspace) / "music_analysis.json").write_text(
        json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _analyze_all(tracks, workspace):
    """BPM/energy per track, cached by path + size + mtime in workspace/music_analysis.json."""
    cache = _load_cache(workspace)
    out, dirty = {}, False
    for n, t in enumerate(tracks, 1):
        key = _key(t)
        hit = cache.get(str(t))
        if hit and hit.get("key") == key:
            out[t] = hit
            continue
        print(f"[beat_detector] ({n}/{len(tracks)}) listening to {t.name}")  # drives the UI bar
        try:
            feat = _features(t)
        except ImportError:
            print("[beat_detector] librosa not installed, cannot match tempo/energy")
            return {}
        except Exception as e:
            print(f"[beat_detector] could not analyze '{t.name}' ({e})")
            continue
        out[t] = cache[str(t)] = {"key": key, **feat}
        dirty = True
    if dirty:
        _save_cache(workspace, cache)
    return out


def _score(feat, vibe):
    """Lower is better: distance to the vibe's tempo range (octave-tolerant) + energy gap."""
    spec = VIBES[vibe]
    lo, hi = spec["bpm"]
    dist = lambda x: 0.0 if lo <= x <= hi else min(abs(x - lo), abs(x - hi))
    t = feat["bpm"]
    tempo_d = min(dist(t), dist(t / 2) + 8, dist(t * 2) + 8)  # half/double time is a weaker fit
    return tempo_d / 20 + abs(feat["energy"] - spec["energy"]) * 2


# ---------------------------------------------------------------- Jamendo ------------------
def _client_id():
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass
    return os.getenv("JAMENDO_CLIENT_ID", "").strip()


_CLIENT_ID_RE = re.compile(r"(client_id=)[^&\s'\"<>)]+", re.IGNORECASE)


def _mask(text, client_id=""):
    """Hide the Jamendo client_id in error text (requests puts the full query URL in
    HTTPError / ConnectionError messages) before it reaches stdout -> /api/logs."""
    text = _CLIENT_ID_RE.sub(r"\1***", str(text))
    return text.replace(client_id, "***") if client_id else text


def _is_safe(licence):
    """True only for a known licence that allows a video that earns money and stays the owner's."""
    return bool(licence) and not any(x in licence for x in RESTRICTED)


def _jamendo_search(client_id, vibe, strict):
    import requests
    spec = VIBES[vibe]
    params = {"client_id": client_id, "format": "json", "limit": 30,
              "fuzzytags": spec["query"], "speed": spec["speed"],
              "vocalinstrumental": "instrumental", "audioformat": "mp32",
              "audiodlformat": "mp32", "boost": "popularity_total",
              "durationbetween": f"{API_DURATION[0]}_{API_DURATION[1]}"}
    if strict:  # commercial-safe: no NonCommercial / NoDerivatives / ShareAlike licenses
        params.update(ccnc="false", ccnd="false", ccsa="false")
    r = requests.get(JAMENDO_URL, params=params, timeout=API_TIMEOUT_S)
    r.raise_for_status()
    data = r.json()
    if data.get("headers", {}).get("status") != "success":
        raise RuntimeError(data.get("headers", {}).get("error_message") or "Jamendo error")
    return [t for t in data.get("results", [])
            if t.get("audiodownload_allowed") and t.get("audiodownload")
            and (not strict or _is_safe(t.get("license_ccurl")))]


def _jamendo_download(cfg, t, vibe, strict):
    """Download (or reuse cached) one Jamendo track. Returns (path, attribution)."""
    import requests
    lic = t.get("license_ccurl", "")
    commercial_safe = _is_safe(lic)
    cache = Path(cfg["api_cache_folder"]).expanduser()
    cache = cache if cache.is_absolute() else ROOT / cache
    cache.mkdir(parents=True, exist_ok=True)
    dst = cache / f"jamendo_{t['id']}.mp3"
    if not dst.is_file() or dst.stat().st_size == 0:
        print(f"[beat_detector] downloading Jamendo track '{t.get('name')}'")
        with requests.get(t["audiodownload"], timeout=API_TIMEOUT_S * 4, stream=True) as r:
            r.raise_for_status()
            tmp = dst.with_suffix(".part")
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)
            tmp.replace(dst)
    attribution = {
        "title": t.get("name", ""), "artist": t.get("artist_name", ""),
        "license_url": lic, "track_url": t.get("shareurl", ""),
        "commercial_safe": commercial_safe,
        "credit": f"Music: \"{t.get('name', '')}\" by {t.get('artist_name', '')} "
                  f"(Jamendo) - {lic}",
    }
    dst.with_suffix(".json").write_text(json.dumps({**attribution, "vibe": vibe},
                                                   indent=2, ensure_ascii=False), encoding="utf-8")
    if not strict or not commercial_safe:
        print("[beat_detector] WARNING: no commercial-safe match, check the license: " + lic)
    return dst, attribution


def _jamendo_pick(cfg, vibe, count=1):
    """Return up to `count` (path, attribution) Jamendo tracks (cached/downloaded), or []."""
    client_id = _client_id()
    if not client_id:
        print("[beat_detector] JAMENDO_CLIENT_ID missing in .env, using local music")
        return []
    try:
        results, strict = _jamendo_search(client_id, vibe, strict=True), True
        if not results:
            results, strict = _jamendo_search(client_id, vibe, strict=False), False
        if not results:
            print(f"[beat_detector] Jamendo returned no downloadable '{vibe}' tracks")
            return []
    except Exception as e:
        print(f"[beat_detector] Jamendo request failed ({_mask(e, client_id)}), using local music")
        return []
    picks = []
    for t in results[:max(1, count)]:
        try:
            picks.append(_jamendo_download(cfg, t, vibe, strict))
        except Exception as e:
            print(f"[beat_detector] Jamendo download failed ({_mask(e, client_id)})")
    return picks


def _local_attribution(track):
    artist, _, title = track.stem.partition(" - ")
    return {"title": title or track.stem, "artist": artist if title else "",
            "license_url": "", "track_url": "", "commercial_safe": None,
            "credit": f"Music: {track.stem}"}


# ---------------------------------------------------------------- beats --------------------
def _detect(track):
    """Return (tempo_bpm, beat_times_seconds, duration_seconds, measured)."""
    try:
        import librosa
        y, sr = librosa.load(str(track), sr=22050, mono=True)
        tempo, frames = librosa.beat.beat_track(y=y, sr=sr)
        beats = librosa.frames_to_time(frames, sr=sr).tolist()
        tempo = float(tempo if getattr(tempo, "ndim", 0) == 0 else tempo[0])
        if beats:
            return tempo, beats, float(len(y) / sr), True
        print("[beat_detector] librosa found no beats, using constant-tempo grid")
    except ImportError:
        print("[beat_detector] librosa not installed, using constant-tempo grid")
    except Exception as e:
        print(f"[beat_detector] librosa failed ({e}), using constant-tempo grid")
    dur = _ffprobe_duration(track)
    step = 60.0 / FALLBACK_BPM
    return FALLBACK_BPM, [round(i * step, 3) for i in range(int(dur / step) + 1)], dur, False


def _beats(track, workspace):
    """_detect, remembered next to the track's BPM/energy (it decodes the whole song)."""
    cache, key = _load_cache(workspace), _key(track)
    entry = cache.get(str(track)) or {}
    if entry.get("key") == key and entry.get("beats"):
        return entry["tempo"], entry["beats"], entry["duration"]
    tempo, beats, duration, measured = _detect(track)
    if measured and entry.get("key") == key:
        cache[str(track)] = {**entry, "tempo": tempo, "beats": beats, "duration": duration}
        _save_cache(workspace, cache)
    return tempo, beats, duration


def _music_folder(settings):
    """The local music folder; a relative path is taken from the project root, not the cwd."""
    folder = Path(settings.get("audio", {}).get("music_folder") or "").expanduser()
    return folder if folder.is_absolute() else ROOT / folder


def run(settings, mode, input_dir, workspace, index):
    plan_path = Path(workspace) / "audio_plan.json"
    plan_path.unlink(missing_ok=True)
    cfg = _cfg(settings)
    if not cfg["enabled"]:
        print("[beat_detector] disabled, skipping")
        return index
    source = cfg["music_source"] if cfg["music_source"] in ("api", "local", "hybrid") else "hybrid"
    vibe, votes = detect_vibe(index, mode, cfg["vibe"])
    print(f"[beat_detector] vibe '{vibe}' (votes {votes}), source '{source}'")

    size = max(1, int(cfg["playlist_size"]))
    if size > 1 and mode.get("montage"):   # music all the way through: a long one needs more songs
        size = max(size, MONTAGE_PLAYLIST)
    api = _jamendo_pick(cfg, vibe, size) if source in ("api", "hybrid") else []
    candidates = {}  # path -> (origin, attribution)
    for path, attr in api:
        candidates[path] = ("jamendo", attr)
    if source != "api" or not api:  # "api" uses the local folder only as a fallback
        folder = _music_folder(settings)
        local = sorted(p for p in folder.glob("*") if p.is_file() and p.suffix.lower() in EXTS
                       and not p.name.startswith(".")) if folder.is_dir() else []
        for p in local:
            candidates[p] = ("local", _local_attribution(p))
    feats = _analyze_all(list(candidates), workspace)
    for p in [p for p in candidates if p not in feats and not _ffprobe_duration(p)]:
        print(f"[beat_detector] {p.name} cannot be played, left out")
        if candidates.pop(p)[0] == "jamendo":
            p.unlink(missing_ok=True)  # e.g. an error page: download it again next time
    if not candidates:
        print("[beat_detector] NOTICE: no music was found, scenery keeps its own sound. Put songs into the "
              "music folder or save a Jamendo key in Settings")
        return index
    rank = lambda p: (_score(feats[p], vibe) - (API_BONUS if candidates[p][0] == "jamendo" else 0)
                      if p in feats else 99)
    ranked = sorted(candidates, key=lambda p: (rank(p), p.name))
    # Playlist: the best matches within the slack; topped up to 2 so chapters can alternate.
    playlist = [p for p in ranked if rank(p) <= rank(ranked[0]) + PLAYLIST_SLACK][:size]
    if len(playlist) < min(2, size):
        playlist = ranked[:min(2, size)]
    for p in ranked[:max(3, size)]:
        if p in feats:
            print(f"[beat_detector]   {'*' if p in playlist else ' '} {p.name}: "
                  f"{feats[p]['bpm']:.0f} BPM, energy {feats[p]['energy']:.2f}, "
                  f"score {_score(feats[p], vibe):.2f}")

    tracks = []
    for n, p in enumerate(playlist, 1):
        origin, attribution = candidates[p]
        print(f"[beat_detector] ({n}/{len(playlist)}) beats of {p.name}")  # drives the UI bar
        tempo, beats, duration = _beats(p, workspace)
        tracks.append({"track": str(p), "source": origin, "energy": feats.get(p, {}).get("energy"),
                       "attribution": attribution, "tempo": round(tempo, 1),
                       "duration": round(duration, 2), "beats": [round(b, 3) for b in beats]})
        print(f"[beat_detector] chapter track {len(tracks)}: '{p.name}' ({origin}): "
              f"{len(beats)} beats @ ~{tempo:.0f} BPM")
        print(f"[beat_detector] {attribution['credit']}")
    limited = [p.name for p in playlist if candidates[p][1].get("commercial_safe") is False]
    if limited:
        print(f"[beat_detector] NOTICE: {len(limited)} song(s) have no license that clearly allows a video that earns money: "
              f"{', '.join(limited)}")
    plan_path.write_text(json.dumps({**tracks[0], "vibe": vibe, "vibe_votes": votes,
                                     "tracks": tracks}, indent=2, ensure_ascii=False), encoding="utf-8")
    return index
