"""transcriber: mlx-whisper (Apple Silicon) speech-to-text, cached in media_index.json.

Reads the light proxy's audio track, so the raw 4K file on the SSD is never touched.
"""

# Auto-rendered by the UI settings drawer. Read from settings["transcriber"]
# (language falls back to settings["general"]["language"]).
SETTINGS_SCHEMA = {
    "language": {"type": "string", "default": "tr", "label": "Language code"},
    "whisper_model": {"type": "choice",
                      "options": ["tiny", "base", "small", "medium", "large-v3-turbo"],
                      "default": "small", "label": "Whisper model size"},
    "no_speech_threshold": {"type": "number", "default": 0.6,
                            "label": "Drop segments with no-speech probability above this"},
}


def _cfg(settings):
    user = dict(settings.get("transcriber", {}))
    user.setdefault("language", settings.get("general", {}).get("language"))
    return {k: (user[k] if user.get(k) is not None else v["default"])
            for k, v in SETTINGS_SCHEMA.items()}


def _repo(size):
    return ("mlx-community/whisper-large-v3-turbo" if size == "large-v3-turbo"
            else f"mlx-community/whisper-{size}-mlx")


def run(settings, mode, input_dir, workspace, index):
    import mlx_whisper  # imported lazily so the UI can load the schema without it

    cfg = _cfg(settings)
    repo = _repo(cfg["whisper_model"])
    todo = [(cid, c) for cid, c in index["clips"].items()
            if "has_speech" not in c and "too_short" not in c.get("flags", [])]
    print(f"[transcriber] {len(todo)} clip(s) to transcribe "
          f"({len(index['clips']) - len(todo)} cached/skipped), model={repo}")

    for cid, clip in todo:
        src = clip.get("proxy_path") or clip["path"]
        print(f"[transcriber] {cid} {src}")
        try:
            res = mlx_whisper.transcribe(src, path_or_hf_repo=repo, language=cfg["language"],
                                         word_timestamps=False, verbose=None,
                                         # avoid repetitive hallucination loops on music/noise
                                         condition_on_previous_text=False)
        except Exception as e:
            print(f"[transcriber] FAILED {cid}: {e}")
            continue
        segs = [{"start": round(s["start"], 2), "end": round(s["end"], 2),
                 "text": s["text"].strip()}
                for s in res.get("segments", [])
                if s["text"].strip() and s.get("no_speech_prob", 0) <= cfg["no_speech_threshold"]]
        clip["transcript_segments"] = segs
        clip["transcript"] = " ".join(s["text"] for s in segs)
        clip["has_speech"] = bool(segs)
        _save(workspace, index)  # incremental: keep progress if interrupted
    return index


def _save(workspace, index):
    import json
    from pathlib import Path
    (Path(workspace) / "media_index.json").write_text(
        json.dumps(index, indent=2, ensure_ascii=False))
