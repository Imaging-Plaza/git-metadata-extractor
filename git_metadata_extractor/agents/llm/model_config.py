"""
Model Configuration System

Centralized configuration for different providers and models used across the application.
Supports OpenAI, OpenRouter, OpenAI-compatible endpoints, and Ollama (local and remote).
"""

import functools
import itertools
import json
import logging
import os
import threading
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_API_KEY_LOCK = threading.Lock()
_API_KEY_CYCLES: Dict[str, "itertools.cycle"] = {}
_API_KEY_SOURCES: Dict[str, str] = {}


def _next_api_key(env_var: str) -> str:
    """Round-robin a single token out of a comma-separated env value.

    Supports the same multi-token pattern as `GME_GITHUB_TOKEN`
    (`ghp_A,ghp_B,...`): set `RCP_TOKEN=sk-A,sk-B` and every LLM model
    instantiation pulls the next key. Locked per-env-var so different
    providers (`RCP_TOKEN`, `OPENAI_API_KEY`, ...) keep independent cycles.
    Per-process cycle — with multiple uvicorn workers the rotation is
    independent per worker, but the overall call volume splits roughly
    evenly across tokens.
    """
    raw = os.getenv(env_var) or ""
    if "," not in raw:
        return raw.strip()
    with _API_KEY_LOCK:
        cached_source = _API_KEY_SOURCES.get(env_var)
        if raw != cached_source or env_var not in _API_KEY_CYCLES:
            tokens = [t.strip() for t in raw.split(",") if t.strip()]
            if not tokens:
                _API_KEY_CYCLES.pop(env_var, None)
                _API_KEY_SOURCES[env_var] = raw
                return ""
            _API_KEY_CYCLES[env_var] = itertools.cycle(tokens)
            _API_KEY_SOURCES[env_var] = raw
        return next(_API_KEY_CYCLES[env_var])

# Default model configurations
MODEL_CONFIGS = {
    "run_llm_analysis": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 16000,
            "timeout": 600.0,
            "allow_tools": True,  # Enable tool usage for this model
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 600.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "ollama",
        #     "model": "llama3.2",
        #     "base_url": "http://localhost:11434/v1",
        #     "max_retries": 2,
        #     "temperature": 0.3,
        #     "timeout": 600.0,
        # },
    ],
    "run_user_enrichment": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 8000,
            "timeout": 300.0,
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
    ],
    "run_organization_enrichment": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 8000,
            "timeout": 300.0,
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
    ],
    "run_linked_entities_enrichment": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.1,
            "max_tokens": 12000,
            "timeout": 300.0,
            "allow_tools": True,  # Uses Infoscience search tools
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 3,
        #     "temperature": 0.1,
        #     "max_tokens": 12000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
    ],
    "run_epfl_assessment": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 8000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools needed for assessment
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
    ],
    "run_url_validation": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 4000,
            "timeout": 60.0,
            "allow_tools": False,  # No tools needed for validation
        },
        # {
        #     "provider": "openai",
        #     "model": "gpt-4o-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 4000,
        #     "timeout": 60.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.0-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 4000,
        #     "timeout": 60.0,
        # },
    ],
    "run_context_compiler": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 16000,
            "timeout": 600.0,
            "allow_tools": False,  # No tools - only use repository content and GIMIE data
        },
    ],
    "run_structured_output": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 16000,
            "timeout": 600.0,
            "allow_tools": False,  # No tools for structured output
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 600.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 600.0,
        # },
    ],
    "run_repository_classifier": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 8000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools - classifies from compiled context
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
    ],
    "run_organization_identifier": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 8000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools - identifies from compiled context
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
    ],
    "run_epfl_final_checker": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 16000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools - analyzes enriched data only
        },
    ],
    "run_linked_entities_searcher": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 12000,
            "timeout": 400.0,
            "allow_tools": True,  # Needs Infoscience search tools
        },
    ],
    "run_user_context_compiler": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 16000,
            "timeout": 600.0,
            "allow_tools": True,  # Uses ORCID, Infoscience, web search tools
        },
    ],
    "run_user_structured_output": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 8000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools for structured output
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
    ],
    "run_user_classifier": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 4000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools - classifies from compiled context
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 4000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
    ],
    "run_organization_context_compiler": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 16000,
            "timeout": 600.0,
            "allow_tools": True,  # Uses Infoscience, web search tools
        },
    ],
    "run_organization_structured_output": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 3,
            "temperature": 0.2,
            "max_tokens": 8000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools for structured output
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 3,
        #     "temperature": 0.2,
        #     "max_tokens": 16000,
        #     "timeout": 300.0,
        # },
    ],
    "run_organization_classifier": [
        {
            "provider": "openai-compatible",
            "model": "openai/gpt-oss-120b",
            "base_url": "https://inference-rcp.epfl.ch/v1",
            "api_key_env": "RCP_TOKEN",
            "max_retries": 2,
            "temperature": 0.1,
            "max_tokens": 4000,
            "timeout": 300.0,
            "allow_tools": False,  # No tools - classifies from compiled context
        },
        # {
        #     "provider": "openai",
        #     "model": "o4-mini",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 4000,
        #     "timeout": 300.0,
        # },
        # {
        #     "provider": "openrouter",
        #     "model": "google/gemini-2.5-flash",
        #     "max_retries": 2,
        #     "temperature": 0.1,
        #     "max_tokens": 8000,
        #     "timeout": 300.0,
        # },
    ],
}

# Environment variable mappings
ENV_VAR_MAPPINGS = {
    "run_llm_analysis": "LLM_ANALYSIS_MODELS",
    "run_user_enrichment": "USER_ENRICHMENT_MODELS",
    "run_organization_enrichment": "ORG_ENRICHMENT_MODELS",
    "run_linked_entities_enrichment": "linked_entities_ENRICHMENT_MODELS",
    "run_epfl_assessment": "EPFL_ASSESSMENT_MODELS",
    "run_repository_classifier": "REPOSITORY_CLASSIFIER_MODELS",
    "run_organization_identifier": "ORGANIZATION_IDENTIFIER_MODELS",
    "run_url_validation": "URL_VALIDATION_MODELS",
    "run_context_compiler": "CONTEXT_COMPILER_MODELS",
    "run_structured_output": "STRUCTURED_OUTPUT_MODELS",
    "run_epfl_final_checker": "EPFL_FINAL_CHECKER_MODELS",
    "run_linked_entities_searcher": "LINKED_ENTITIES_SEARCHER_MODELS",
    "run_user_context_compiler": "USER_CONTEXT_COMPILER_MODELS",
    "run_user_structured_output": "USER_STRUCTURED_OUTPUT_MODELS",
    "run_user_classifier": "USER_CLASSIFIER_MODELS",
    "run_organization_context_compiler": "ORGANIZATION_CONTEXT_COMPILER_MODELS",
    "run_organization_structured_output": "ORGANIZATION_STRUCTURED_OUTPUT_MODELS",
    "run_organization_classifier": "ORGANIZATION_CLASSIFIER_MODELS",
}


def load_model_config(analysis_type: str) -> List[Dict[str, Any]]:
    """
    Load model configuration for a specific analysis type.

    Args:
        analysis_type: The analysis type (e.g., "run_llm_analysis")

    Returns:
        List of model configurations
    """
    # Check for environment variable override
    env_var = ENV_VAR_MAPPINGS.get(analysis_type)
    if env_var and os.getenv(env_var):
        try:
            env_config = json.loads(os.getenv(env_var))
            logger.info(f"Using environment variable configuration for {analysis_type}")
            return env_config
        except json.JSONDecodeError as e:
            logger.error(f"Invalid JSON in {env_var}: {e}")
            logger.info(f"Falling back to default configuration for {analysis_type}")

    configs = list(MODEL_CONFIGS.get(analysis_type, []))

    # Swap the `model` field across every profile when an override env var is
    # set. Useful when the default model on a shared inference endpoint is
    # degraded and a temporary fallback is needed without editing this file.
    override = os.getenv("V2_LLM_MODEL_OVERRIDE")
    if override and configs:
        configs = [{**c, "model": override} for c in configs]

    # Swap the provider too, e.g. to compare models served elsewhere.
    provider_override = os.getenv("V2_LLM_PROVIDER_OVERRIDE")
    if provider_override and configs:
        key_env = os.getenv("V2_LLM_API_KEY_ENV_OVERRIDE")
        configs = [
            {
                **{k: v for k, v in c.items() if k != "base_url" or provider_override == "openai-compatible"},
                "provider": provider_override,
                **({"api_key_env": key_env} if key_env else {}),
            }
            for c in configs
        ]

    return configs


# Models whose arguments come back garbled when the server forces a tool call:
# Qwen4 answers `{"pulse": "repositoryType"}` where it returns the requested
# `pulse:discipline` list when it may choose to call the tool itself. Claude
# models think by default, and the Messages API does not force a tool call
# while the model thinks.
_NO_FORCED_TOOL_CALLS = ("Qwen/Qwen4", "claude-")


def uses_forced_tool_calls(model_name: str) -> bool:
    return not model_name.startswith(_NO_FORCED_TOOL_CALLS)


def _tool_choice_profile(model_name: str) -> Any:
    """Let the affected models choose; ``None`` keeps the provider's default."""
    if uses_forced_tool_calls(model_name):
        return None
    from dataclasses import replace

    from pydantic_ai.profiles.openai import openai_model_profile

    return replace(
        openai_model_profile(model_name),
        openai_supports_tool_choice_required=False,
    )


# Some connections to the EPFL inference server are never accepted (seen over
# IPv4 from containers, a few in a hundred). The runtime gives up on a
# connection after two seconds; the transport then opens a new one, with
# backoff. Only connection attempts are repeated: a request that reached the
# server is never sent twice here.
_CONNECT_RETRIES = 4


@functools.cache
def _retrying_http_client() -> Any:
    import httpx
    from pydantic_ai.models import get_user_agent

    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout=600, connect=5),
        headers={"User-Agent": get_user_agent()},
        transport=httpx.AsyncHTTPTransport(retries=_CONNECT_RETRIES),
    )


def _http_client() -> Any:
    """One shared client per process, replaced if something closed it."""
    client = _retrying_http_client()
    if client.is_closed:
        _retrying_http_client.cache_clear()
        client = _retrying_http_client()
    return client


_ANTHROPIC_MAX_RETRIES = 6  # rate limits: the SDK waits as the API asks


@functools.cache
def _anthropic_model_class() -> Any:
    from pydantic_ai.models.anthropic import AnthropicModel

    class _ChoosingAnthropicModel(AnthropicModel):
        """Lets the model choose its tool calls: it cannot be forced to call one while it thinks."""

        def _infer_tool_choice(self, *args: Any, **kwargs: Any) -> Any:
            choice = super()._infer_tool_choice(*args, **kwargs)
            if isinstance(choice, dict) and choice.get("type") == "any":
                return {**choice, "type": "auto"}
            return choice

    return _ChoosingAnthropicModel


@functools.cache
def _anthropic_client(api_key: str) -> Any:
    from anthropic import AsyncAnthropic

    from git_metadata_extractor.agents.llm.spend_guard import guarded_http_client

    return AsyncAnthropic(
        api_key=api_key,
        max_retries=_ANTHROPIC_MAX_RETRIES,
        http_client=guarded_http_client(),
    )


def _anthropic_model(model_name: str, api_key_env: str) -> Any:
    from pydantic_ai.providers.anthropic import AnthropicProvider

    provider = AnthropicProvider(anthropic_client=_anthropic_client(_next_api_key(api_key_env)))
    if uses_forced_tool_calls(model_name):
        from pydantic_ai.models.anthropic import AnthropicModel

        return AnthropicModel(model_name, provider=provider)
    return _anthropic_model_class()(model_name, provider=provider)


def create_pydantic_ai_model(config: Dict[str, Any]):
    """
    Create a PydanticAI model from configuration using proper providers.

    Args:
        config: Model configuration dictionary

    Returns:
        PydanticAI model instance
    """
    from pydantic_ai.models.openai import OpenAIChatModel
    from pydantic_ai.providers.ollama import OllamaProvider
    from pydantic_ai.providers.openai import OpenAIProvider
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    provider = config.get("provider", "openai")
    model_name = config.get("model", "gpt-4o")

    if provider == "openai":
        return OpenAIChatModel(model_name)
    elif provider == "openrouter":
        return OpenAIChatModel(
            model_name,
            provider=OpenRouterProvider(api_key=os.getenv("OPENROUTER_API_KEY")),
        )
    elif provider == "openai-compatible":
        # For OpenAI-compatible endpoints, use OpenAIProvider with base_url
        api_key_env = config.get("api_key_env", "OPENAI_API_KEY")
        base_url = config.get("base_url")
        if not base_url:
            raise ValueError("openai-compatible provider requires base_url")
        return OpenAIChatModel(
            model_name,
            provider=OpenAIProvider(
                base_url=base_url,
                api_key=_next_api_key(api_key_env),
                http_client=_http_client(),
            ),
            profile=_tool_choice_profile(model_name),
        )
    elif provider == "anthropic":
        return _anthropic_model(model_name, config.get("api_key_env") or "ANTHROPIC_API_KEY")
    elif provider == "ollama":
        base_url = config.get("base_url", "http://localhost:11434/v1")
        # Ensure base_url ends with /v1 for Ollama
        if not base_url.endswith("/v1"):
            base_url = base_url.rstrip("/") + "/v1"
        return OpenAIChatModel(
            model_name,
            provider=OllamaProvider(base_url=base_url),
        )
    else:
        logger.warning(f"Unknown provider {provider}, defaulting to openai")
        return OpenAIChatModel(model_name)


# Old helper functions removed - now using proper PydanticAI providers


def get_model_parameters(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Get model parameters from configuration, filtering out non-parameter keys.

    Args:
        config: Model configuration dictionary

    Returns:
        Dictionary of model parameters
    """
    # Keys that are not model parameters
    non_param_keys = {
        "provider",
        "model",
        "max_retries",
        "timeout",
        "base_url",
        "api_key_env",
        "max_completion_tokens",
        "allow_tools",  # Tool access flag, not a model parameter
    }

    # Filter out non-parameter keys
    params = {k: v for k, v in config.items() if k not in non_param_keys}

    # Handle special cases for different providers
    provider = config.get("provider", "openai")

    if provider == "ollama":
        # Ollama uses different parameter names
        if "max_tokens" in params:
            params["num_predict"] = params.pop("max_tokens")

    # Handle OpenAI reasoning models
    if provider == "openai" and config.get("model", "").startswith(("o3", "o4")):
        # Reasoning models use max_completion_tokens instead of max_tokens
        if "max_completion_tokens" in config:
            params["max_completion_tokens"] = config["max_completion_tokens"]
            params.pop("max_tokens", None)
        # Reasoning models don't use temperature
        params.pop("temperature", None)

    if provider == "anthropic":
        # Current Claude models reject sampling settings other than the default;
        # effort sets how much the model thinks.
        params.pop("temperature", None)
        params["extra_body"] = {
            "output_config": {"effort": config.get("effort") or os.getenv("V2_ANTHROPIC_EFFORT") or "medium"},
        }
    params.pop("effort", None)

    return params


def validate_config(config: Dict[str, Any]) -> bool:
    """
    Validate a model configuration.

    Args:
        config: Model configuration dictionary

    Returns:
        True if valid, False otherwise
    """
    required_keys = ["provider", "model", "max_retries"]

    for key in required_keys:
        if key not in config:
            logger.error(f"Missing required key '{key}' in model configuration")
            return False

    provider = config.get("provider")

    # Validate provider-specific requirements
    if provider == "openai-compatible":
        if "base_url" not in config:
            logger.error("openai-compatible provider requires 'base_url'")
            return False

    if provider == "ollama":
        # base_url is optional for Ollama (defaults to localhost)
        pass

    # Validate retry count
    max_retries = config.get("max_retries", 0)
    if not isinstance(max_retries, int) or max_retries < 1:
        logger.error("max_retries must be a positive integer")
        return False

    return True


def get_retry_delay(attempt: int) -> float:
    """
    Calculate retry delay using exponential backoff.

    Args:
        attempt: Current attempt number (0-based)

    Returns:
        Delay in seconds
    """
    return 2**attempt  # 2s, 4s, 8s, etc.
