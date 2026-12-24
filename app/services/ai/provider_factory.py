from app.core.config import settings
from app.services.ai.groq_provider import GroqProvider, ProviderError


def get_provider():
    if settings.ai_provider.lower() != "groq":
        raise ProviderError("Only the configured Groq provider is implemented in this phase", code="unsupported_provider")
    return GroqProvider()
