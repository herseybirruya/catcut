# [Your Channel Name] — Editing Playbook (Pacing & Storytelling Rules)

> Channel-specific voice, tone and "never do" rules live in `channel_dna.md` (see `channel_dna.example.md`).

These concrete editing rules guide `ai_director.py` (narrative & cut decisions) and `renderer.py` (audio/visual transitions). Keep edits tight, rhythmic, and story-first.

## 1. Audio-First Narrative Spine (`cinematic_vlog`)
- Build the sequence around the spoken story (`a_roll`) first; treat `b_roll` as visual support, location transitions, or breathing room—not filler.
- Prefer concise, high-energy spoken moments over long, rambling explanations.

## 2. Cold Open Hook (First 5–10 Seconds)
- Open the video with a punchy 3–6 second teaser: either the funniest/most intriguing spoken line or the highest-impact visual moment from the footage, before settling into the main flow.

## 3. The Pacing Rollercoaster (Intentional Variation)
- Avoid staying at one uniform speed: constant fast cuts exhaust viewers, while constant slow shots bore them.
- Alternate between energetic, quick-cut montage bursts (1.5–3.5s clips) and calmer, slower spoken or scenic moments.
- Account for motion & framing: shaky/fast handheld shots feel faster and should be cut shorter; stable wide scenic shots can breathe slightly longer.

## 4. Visual Pattern Interrupts (B-Roll Overlays)
- Avoid leaving a single static talking-head angle on screen for more than ~10–12 seconds straight.
- When a spoken segment runs longer, overlay 3–5 seconds of contextually relevant `b_roll` on top while keeping the speaker's audio continuous underneath.

## 5. J-Cuts & L-Cuts (Smooth Audio Bridges)
- Where supported by the renderer, overlap audio by ~0.5–0.8s across scene transitions (J-cut: next scene's audio starts slightly before the video cuts; L-cut: current audio lingers briefly over the next visual) to eliminate abrupt, robotic cuts.

## 6. Strategic Silence & Contrast
- Silence is a pacing tool. Keep background music OFF during normal `a_roll` dialogue, and drop music cleanly before punchlines or emotional reactions so the contrast snaps viewer attention back.

## 7. Ruthless Cutting ("Kill Your Darlings") & Topic Caps
- Cut repetitive phrasing, dead pauses (>0.7s), and redundant B-roll even if individual shots look nice.
- Aim to keep each distinct location or sub-topic tight (~2–3 minutes max) so the vlog feels dense and watchable rather than stretched.

## 8. Punchy Outro
- Reserve the final 10–15 seconds for a memorable spoken sign-off, a laugh, or the strongest stable visual shot, paired with a clean musical resolve/fade-out.
