"""media_tagger: tag each clip ONCE via the AI provider on its 360p proxy; cache forever."""
import json
from pathlib import Path

# Auto-rendered by the UI settings drawer. Read from settings["media_tagger"].
SETTINGS_SCHEMA = {
    "enabled": {"type": "bool", "default": True, "label": "Enable AI visual tagging"},
    "max_tags": {"type": "number", "default": 8, "label": "Max tags per clip"},
}


def _cfg(settings):
    user = settings.get("media_tagger", {})
    return {k: user.get(k, v["default"]) for k, v in SETTINGS_SCHEMA.items()}


def _save(workspace, index):
    (Path(workspace) / "media_index.json").write_text(
        json.dumps(index, indent=2, ensure_ascii=False))


def run(settings, mode, input_dir, workspace, index):
    cfg = _cfg(settings)
    if not cfg["enabled"]:
        print("[media_tagger] disabled in settings, skipping")
        return index

    todo = [(cid, c) for cid, c in index["clips"].items()
            if not c.get("tags") and c.get("proxy_path") and Path(c["proxy_path"]).exists()]
    print(f"[media_tagger] {len(todo)} untagged clip(s)")
    if not todo:
        return index

    from providers import get_provider  # lazy: no API client unless there is work
    provider = get_provider(settings)

    for cid, clip in todo:
        print(f"[media_tagger] tagging {cid}")
        try:
            res = provider.analyze_clip(clip["proxy_path"], max_tags=int(cfg["max_tags"]))
        except Exception as e:
            print(f"[media_tagger] FAILED {cid}: {e}")
            continue
        # privacy tags (child_visible / plate_visible) come from the same single Gemini call
        clip["tags"] = res["tags"]
        clip["visual_summary"] = res["visual_summary"]
        clip["flags"] = sorted(set(clip.get("flags", [])) | set(res["flags"]))
        _save(workspace, index)  # incremental
    return index
