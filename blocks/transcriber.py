"""transcriber: mlx-whisper (Apple Silicon) speech-to-text with a faster-whisper
fallback (Windows/Linux/Intel Mac), cached in media_index.json.

Reads the light proxy's audio track, so the raw 4K file on the SSD is never touched.
"""
import os
import re
from importlib import import_module

# what Whisper writes in Turkish over music and silence: a subtitle credit nobody has said
CREDIT_RE = re.compile(r"\s*altyaz[ıi]\s+m\.?\s*k\.?\s*$", re.I)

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


def _say_download(module, find, name):
    """The first run fetches the model without a word for minutes: say so. (The UI translates the line.)"""
    try:
        getattr(import_module(module), find)(name, local_files_only=True)
    except Exception:
        print("[transcriber] downloading the speech model (first time only)", flush=True)


def _engine(cfg):
    """Return (label, transcribe(src) -> {"segments": [{start, end, text, no_speech_prob}]}).

    Primary: mlx-whisper on Apple Silicon macOS. Fallback (other OS, Intel Mac, or mlx
    missing): faster-whisper, float16 on CUDA, int8 on CPU. Both yield the same dict shape.
    Libraries are imported lazily so the UI can load the schema without them.
    """
    import platform
    if platform.system() == "Darwin" and platform.machine() == "arm64":
        try:
            import mlx_whisper
            repo = _repo(cfg["whisper_model"])
            _say_download("huggingface_hub", "snapshot_download", repo)
            return f"mlx-whisper:{repo}", lambda src: mlx_whisper.transcribe(
                src, path_or_hf_repo=repo, language=cfg["language"],
                word_timestamps=False, verbose=None,
                # avoid repetitive hallucination loops on music/noise
                condition_on_previous_text=False)
        except ImportError:
            print("[transcriber] mlx-whisper not installed, falling back to faster-whisper")
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("[transcriber] No speech-to-text engine found. "
                           "Install the fallback with: pip install faster-whisper") from None
    try:
        import ctranslate2  # bundled with faster-whisper
        cuda = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        cuda = False
    device, compute = ("cuda", "float16") if cuda else ("cpu", "int8")
    _say_download("faster_whisper.utils", "download_model", cfg["whisper_model"])
    model = WhisperModel(cfg["whisper_model"], device=device, compute_type=compute)

    def _transcribe(src):
        segs, _info = model.transcribe(_pcm(src), language=cfg["language"], word_timestamps=False,
                                       condition_on_previous_text=False)
        return {"segments": [{"start": s.start, "end": s.end, "text": s.text,
                              "no_speech_prob": s.no_speech_prob} for s in segs]}

    def transcribe(src):
        nonlocal model, device
        try:
            return _transcribe(src)
        except Exception as e:
            if device != "cuda":
                raise
            # a GPU without the CUDA runtime libraries fails on the first clip: use the CPU
            print(f"[transcriber] GPU transcription failed ({e}); switching to CPU")
            model, device = WhisperModel(cfg["whisper_model"], device="cpu",
                                         compute_type="int8"), "cpu"
            return _transcribe(src)
    return f"faster-whisper:{cfg['whisper_model']} ({device}/{compute})", transcribe


def _pcm(src):
    """The sound of `src` as 16 kHz mono float32, decoded by FFmpeg. faster-whisper would open the
    file through PyAV, whose releases break it now and then (1.2.1 fails with PyAV 19)."""
    import subprocess

    import numpy as np
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-map", "0:a:0",
                        "-ac", "1", "-ar", "16000", "-f", "f32le", "-"], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", "replace").strip()[-300:] or "FFmpeg failed")
    return np.frombuffer(r.stdout, dtype=np.float32)


def run(settings, mode, input_dir, workspace, index):
    cfg = _cfg(settings)
    todo = [(cid, c) for cid, c in index["clips"].items()
            if "has_speech" not in c and "too_short" not in c.get("flags", [])]
    silent = [c for _, c in todo if not _has_audio(c.get("proxy_path") or c["path"])]
    for clip in silent:  # settled here, so the model is not loaded for them on every run
        clip.update(transcript_segments=[], transcript="", has_speech=False)
    if silent:
        print(f"[transcriber] {len(silent)} clip(s) have no audio track, skipped")
        _save(workspace, index)
        todo = [(cid, c) for cid, c in todo if "has_speech" not in c]
    if not todo:
        print(f"[transcriber] 0 clip(s) to transcribe ({len(index['clips'])} cached/skipped)")
        return index
    label, transcribe = _engine(cfg)
    print(f"[transcriber] {len(todo)} clip(s) to transcribe "
          f"({len(index['clips']) - len(todo)} cached/skipped), model={label}")

    failed, reason = [], ""
    for n, (cid, clip) in enumerate(todo, 1):
        src = clip.get("proxy_path") or clip["path"]
        print(f"[transcriber] ({n}/{len(todo)}) {cid} {src}")  # "(i/N)" drives the UI progress bar
        try:
            res = transcribe(src)
        except Exception as e:
            print(f"[transcriber] FAILED {cid}: {e}")
            failed.append(os.path.basename(clip["path"]))
            reason = reason or str(e)
            continue
        segs = [{"start": round(s["start"], 2), "end": round(s["end"], 2),
                 "text": s["text"].strip()}
                for s in res.get("segments", [])
                if s["text"].strip() and not CREDIT_RE.match(s["text"]) and s.get("no_speech_prob", 0) <= cfg["no_speech_threshold"]]
        clip["transcript_segments"] = segs
        clip["transcript"] = " ".join(s["text"] for s in segs)
        clip["has_speech"] = bool(segs)
        _save(workspace, index)  # incremental: keep progress if interrupted
    if failed and len(failed) == len(todo) and not any(
            "has_speech" in c and _has_audio(c.get("proxy_path") or c["path"]) for c in index["clips"].values()):
        # the engine is broken: no video without its speech. (One clip it cannot read, tried again
        # next to clips that worked before, is only a notice.)
        raise RuntimeError(f"[transcriber] Speech-to-text failed on every clip: {reason}")
    if failed:  # (the UI shows this line)
        more = f" +{len(failed) - 5}" if len(failed) > 5 else ""
        print(f"[transcriber] NOTICE: no speech text for {len(failed)} file(s): "
              f"{', '.join(failed[:5])}{more}")
    return index


def _has_audio(path):
    """False only when ffprobe positively reports no audio stream (drone / timelapse clips)."""
    import subprocess
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                            "stream=index", "-of", "csv=p=0", str(path)],
                           capture_output=True, encoding="utf-8", errors="replace")
    except OSError:
        return True
    return r.returncode != 0 or bool(r.stdout.strip())


def _save(workspace, index):
    """Atomic write: a kill mid-write can never leave a truncated media_index.json."""
    import json
    from pathlib import Path
    path = Path(workspace) / "media_index.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)
