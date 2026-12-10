"""Sync provider I/O must yield the organization-agent loop.

A provider call made on the event-loop thread freezes the whole server for as
long as the call takes — every concurrent job and every `/v2/jobs` poll. On a
network that drops connections that is minutes, long enough for clients to
time out. Mirrors `test_person_agent_async_providers.py`.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from threading import Event

import pytest

from git_metadata_extractor.agents import OrganizationAgentV2, ProviderSet
from git_metadata_extractor.providers.mock_github import MockGitHubProvider
from git_metadata_extractor.providers.mock_infoscience import MockInfoscienceProvider
from git_metadata_extractor.providers.mock_ror import MockRORProvider

ROR_ID = "https://ror.org/02s376052"


@pytest.mark.parametrize(
    ("provider_name", "method_name", "ror_hint"),
    [
        ("github", "get_organization", False),
        ("github", "get_profile_readme", False),
        ("infoscience", "search_orgunit", False),
        ("ror", "search_organizations", False),
        ("ror", "get_organization", True),
    ],
)
def test_organization_provider_io_keeps_event_loop_responsive(
    provider_name,
    method_name,
    ror_hint,
):
    """An event-loop callback can run while each provider call is in flight."""
    request_marker = ContextVar("request_marker", default=None)

    async def exercise():
        providers = ProviderSet(
            github=MockGitHubProvider(),
            ror=MockRORProvider(),
            infoscience=MockInfoscienceProvider(),
        )
        provider = getattr(providers, provider_name)
        original = getattr(provider, method_name)
        loop = asyncio.get_running_loop()
        observations = []

        def blocking(*args, **kwargs):
            # On the loop thread this callback cannot run until we return, so
            # the wait times out; off the loop it runs immediately.
            released = Event()
            loop.call_soon_threadsafe(released.set)
            observations.append((released.wait(1), request_marker.get()))
            return original(*args, **kwargs)

        setattr(provider, method_name, blocking)
        request_marker.set("request-1")
        context = {"org_name": "github"}
        if ror_hint:
            context["ror_id"] = ROR_ID
        result = await OrganizationAgentV2().run(context, providers)
        assert observations, f"{provider_name}.{method_name} was not called"
        assert observations == [(True, "request-1")] * len(observations)
        assert result.data["id"]

    asyncio.run(exercise())
