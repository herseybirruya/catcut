# AGENTS.md — Modular Local-First AI Video Studio

## 1. Project Goal & Philosophy
Build a local-first, modular ("Lego-style") AI video editing studio optimized for Apple Silicon (MacBook Air M4, macOS).
- **Target UX:** "Zero blank page, lazy revision." The user drops a folder, picks a Mode, clicks "Go", and receives a complete draft video with intro, beat-synced B-roll, and music. Revisions happen via Story-like scene cards, tag-based clip swapping, or short chat prompts—no complex multi-track timelines.
- **Occam's Razor:** Keep the architecture minimal. Never use an LLM for tasks deterministic code (FFmpeg, Whisper, librosa) can do locally.
- **Portfolio Standard:** No hardcoded personal paths, channel names, or languages. Everything must be parametric via `settings.json` and `modes/*.json`.

## 2. Hardware & Storage Constraints
- **Machine:** MacBook Air M4 (fanless, Apple Silicon).
- **Local Acceleration:** Use `mlx-whisper` for Turkish/multilingual transcription and FFmpeg `h264_videotoolbox` / `hevc_videotoolbox` for hardware-accelerated proxy and final rendering.
- **Zero-Copy Storage:** Raw 4K footage lives on an external SSD. Never copy raw files to the internal drive. Only generate lightweight 360p proxies inside `workspace/proxies/` and provide a one-click cleanup function.

## 3. Core Architecture (Chef + Lego Blocks)
- **Orchestrator (`orchestrator.py`):** Reads `settings.json` and the selected `modes/<mode>.json`, then runs the listed blocks in sequence. Uses 0 LLM tokens.
- **Shared State:** All blocks communicate strictly through two JSON files in `workspace/`:
  1. `media_index.json`: Cached metadata, transcripts, quality flags (e.g., `blurry`, `too_short`), and AI-generated visual tags (e.g., `#motorcycle`, `#sunset`, `#talking`, `#scenic`) per raw clip.
  2. `edit_plan.json`: Non-destructive timeline of ordered scene cards (clip ID, start/end, tags, audio ducking, overlays, transitions).
- **Lego Blocks (`blocks/`):** Each block is self-contained, exposes a `SETTINGS_SCHEMA` dictionary (so the UI can auto-render its settings toggles), and only reads/updates `media_index.json` or `edit_plan.json`.
- **AI Providers (`providers/`):** Pluggable interface supporting Gemini API (default for visual tagging & video understanding) and Claude API (optional for story structuring & revisions).

## 4. Token Optimization Rules
1. **Tag Once, Cache Forever:** `media_tagger.py` analyzes each clip once (using low-res proxy or keyframes) and writes tags to `media_index.json`. Never re-send videos to the LLM during revisions.
2. **Patch-Only Revisions:** `revision_agent.py` only receives `edit_plan.json` + relevant tag summaries from `media_index.json` and returns minimal JSON patches.
3. **Development Discipline:** When implementing features, modify or create only ONE block per session. Do not refactor unrelated modules.

## 5. UI Guidelines
- Dark mode by default, warm readable cards, minimal visual clutter.
- Main screen: Folder picker + auto-generated Mode buttons from `modes/` + primary "Generate Draft" button.
- Revision screen: Video player + horizontal Story-style scene cards showing each scene's tags, with one-click "Remove", "Swap by Tag", drag-to-reorder, and a single natural-language revision input.
- Settings drawer: Auto-generated from `settings.json` and block schemas.

## 6. UI/UX Non-Negotiables
These rules apply to every UI change; never break them in future sessions.
- **No silent clicks:** Every interactive button must produce immediate visible feedback (toast notification, state/counter update, or explicit error message). Never fail or succeed silently.
- **Disabled clarity:** Any disabled action button must carry a clear `title`/tooltip explaining why it is disabled, and must look visibly disabled.
- **Always-visible editing controls:** Video players used for editing must keep their scrub bar/timeline permanently visible (custom controls beneath the frame), never auto-hiding on mouseout.
