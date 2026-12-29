"""The optional language model. Without a key, or when it fails, callers use their own fixed words.

It only ever writes words. Every number and every decision comes from code.
"""
import asyncio
import logging

from dsd_common.metrics import record_llm

from .settings import settings

log = logging.getLogger("storefront.llm")
TIMEOUT_S = 8
_model = None


def configured() -> bool:
    return bool(settings.azure_openai_endpoint and settings.azure_openai_api_key)


def _get():
    global _model
    if _model is None:
        from langchain_openai import AzureChatOpenAI  # slow to import
        _model = AzureChatOpenAI(
            azure_endpoint=settings.azure_openai_endpoint, api_key=settings.azure_openai_api_key,
            api_version=settings.azure_openai_api_version, azure_deployment=settings.azure_openai_chat_mini,
            temperature=settings.agent_temperature, timeout=TIMEOUT_S, max_retries=0)
    return _model


async def write(system: str, human: str, longest: int = 400) -> str | None:
    if not configured():
        record_llm("storefront", "unconfigured")
        return None
    try:
        model = await asyncio.to_thread(_get)
        reply = await asyncio.wait_for(model.ainvoke([("system", system), ("human", human)]), TIMEOUT_S)
        text = str(reply.content).strip()
    except Exception as e:
        log.warning("model failed (%s); using fixed words", type(e).__name__)
        record_llm("storefront", "fallback")
        return None
    ok = 0 < len(text) <= longest
    record_llm("storefront", "ok" if ok else "fallback")
    return text if ok else None
