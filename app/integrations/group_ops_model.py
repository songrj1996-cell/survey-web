"""Announcement-only model adapter, usable without loading any account or storage modules."""
from app.integrations.llm_client import collect_chat_completion


async def platform_completion(messages, **options):
    # Never fall back to the report model when the announcement stage is unconfigured.
    if not options.get("models") or not all(options["models"]):
        raise ValueError("Missing announcement model")
    output, _ = await collect_chat_completion(messages, **options)
    return output
