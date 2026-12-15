Drop short meme / reaction clips here (.mp4 .mov .webm .gif, ideally 1-5 s),
still images (.png .jpg .jpeg .webp, shown as a small overlay for ~2.5 s) or
sound effects (.mp3 .wav .m4a, mixed over the end of the scene's audio, cut to 3 s
with a short fade-out; the video and the speech are never cut).
Index them with:  python -m blocks.meme_library index
Use one after a scene in workspace/edit_plan.json:
  "meme_after": {"file": "assets/memes/<name>.mp4", "max_sec": 3.0}
These files are git-ignored (personal media), only this README is committed.
