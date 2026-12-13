"""Pluggable AI providers. Add a new provider by subclassing BaseProvider and registering it."""


def get_provider(settings, name=None):
    name = name or settings.get("general", {}).get("default_ai_provider", "gemini")
    if name == "gemini":
        from .gemini_provider import DEFAULT_MODEL, GeminiProvider
        return GeminiProvider(settings.get("ai", {}).get("gemini_model", DEFAULT_MODEL))
    raise ValueError(f"unknown AI provider: {name}")
