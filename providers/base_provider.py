"""Minimal provider interface. Providers only talk to an AI API; blocks own the pipeline."""
from abc import ABC, abstractmethod

QUALITY_FLAGS = ["blurry", "shaky", "pocket_shot"]
SCENE_ROLES = ["intro", "a_roll", "b_roll"]


class BaseProvider(ABC):
    @abstractmethod
    def analyze_clip(self, proxy_path, max_tags=8):
        """Analyze a low-res proxy video (never the raw file).

        Returns {"tags": [str], "visual_summary": str (1 Turkish sentence), "flags": [str]}.
        """

    @abstractmethod
    def generate_edit_plan(self, media_summary, mode_config, settings):
        """Text-only planning call (never sends video).

        media_summary: compact list of clips (id, dur, tags, flags, summary, speech).
        mode_config:   the active modes/<mode>.json.
        settings:      planning constraints chosen by the caller (language, chapter targets...).
        Returns {"chapters": [{"title": str, "scenes": [{"clip_id", "start", "end",
                 "role", "reason"}]}]}.
        """
