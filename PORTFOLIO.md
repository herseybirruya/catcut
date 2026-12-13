# Case Study: Modular Local-First AI Video Studio

## 1. Problem Statement
Traditional video editors (e.g., CapCut, Premiere) create high cognitive load and repetitive manual work for solo travel vloggers dealing with large 4K footage libraries—especially when sorting hours of silent B-roll, cutting speech pauses, and syncing edits to music.

## 2. Solution Overview
A local-first, plugin-based AI video editing studio built for Apple Silicon (M4) that automates 70–80% of the rough-cut workflow. Users select a footage folder and a declarative "Mode" recipe to generate a complete draft video, then refine it through a minimal, Story-card interface with tag-based clip swapping.

## 3. Architectural Highlights
- **Orchestrator + Lego Block Pattern:** Decoupled processing blocks (`proxy`, `transcribe`, `tag`, `beat-sync`, `direct`, `render`) communicating via standardized JSON schemas (`media_index.json`, `edit_plan.json`).
- **Hybrid Local/Cloud Pipeline (Token Optimization):** Heavy media processing and Turkish transcription run locally on Apple Silicon (`mlx-whisper`, FFmpeg `VideoToolbox`), while multimodal LLMs (Gemini / Claude) are invoked only for one-time visual tagging and compact JSON edit planning.
- **Declarative Modes & Auto-Generated Settings:** New editing styles are added via JSON recipes without modifying core code.
- **Zero-Copy External SSD Workflow:** Processes 4K footage directly from external storage using disposable 360p proxies to protect internal SSD capacity.

## 4. Tech Stack
- **Backend & Media:** Python, FFmpeg (`VideoToolbox`), `mlx-whisper`, `librosa`
- **AI Layer:** Pluggable Provider Pattern (Gemini API, Claude API)
- **Frontend:** Dark-mode local web UI (Story-card revision workflow)

## 5. Development Log & Milestones
- [x] **Phase 0 — Architecture & Spec:** Defined modular Lego architecture, token-optimization strategy, tag-based revision model, and `AGENTS.md`.
- [x] **Phase 1A & 1B — Media Pipeline:** Orchestrator, M4 `proxy_maker`, local Turkish `transcriber`, and Gemini `media_tagger` verified on 4K DJI footage.
- [ ] **Phase 1C — AI Director & Renderer:** Chapter-based (5-min) narrative planning (`ai_director`) and M4 hardware-accelerated draft rendering.
- [ ] **Phase 2 — Lazy Revision UI:** Dark-mode web interface, Story cards, tag-based clip swapper, and auto-generated Settings drawer.
- [ ] **Phase 3 — Rhythm & Polish:** Beat-sync engine, Flow intro slot, LUT/subtitle presets, and one-click storage cleanup.
- [ ] **Phase 4 — Open-Source Release:** Public documentation, demo video, and benchmark metrics (render time, token cost per video).
