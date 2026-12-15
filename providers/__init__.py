"""Pluggable AI providers. Add a new provider by subclassing BaseProvider and registering it."""


def get_provider(settings, name=None):
    name = name or settings.get("general", {}).get("default_ai_provider", "gemini")
    if name == "gemini":
        from .gemini_provider import DEFAULT_MODEL, GeminiProvider
        ai = settings.get("ai", {})
        # optional settings ai.gemini_fallback_models: edit-plan models tried if the main one
        # stays unavailable (defaults to gemini_provider.PLAN_FALLBACK_MODELS)
        return GeminiProvider(ai.get("gemini_model", DEFAULT_MODEL),
                              ai.get("gemini_fallback_models"))
    raise ValueError(f"unknown AI provider: {name}")
