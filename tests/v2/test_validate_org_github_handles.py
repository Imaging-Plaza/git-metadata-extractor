from __future__ import annotations

import asyncio
from contextvars import ContextVar
from threading import Event
from typing import Any

from git_metadata_extractor.agents.models import ProviderSet
from git_metadata_extractor.agents.runtime import AgentRuntime
from git_metadata_extractor.pipeline.run import RECONCILED_CHAIN
from git_metadata_extractor.pipeline.runner import run_pipeline
from git_metadata_extractor.pipeline.stages.models import ReconciledEntities
from git_metadata_extractor.pipeline.stages.validate_org_github_handles import (
    validate_org_github_handles,
)
from git_metadata_extractor.pipeline.state import PipelineState
from git_metadata_extractor.providers.detection.github_url_classifier import (
    classify_github_url,
)


class _StubGitHubProvider:
    def __init__(self, lookups: dict[str, dict[str, Any]]) -> None:
        self._lookups = lookups
        self.calls: list[str] = []

    def get_user(self, login: str) -> dict[str, Any]:
        self.calls.append(login)
        return self._lookups.get(login, {})


def _org_with_at_name(name: str) -> dict[str, Any]:
    return {
        "id": f"urn:pulse:test-{name.lstrip('@')}",
        "type": "org:Organization",
        "shacl": "pulse:OrganizationShape",
        "schema:name": name,
        "identifiers": {
            "pulse:ror": None,
            "pulse:githubOrganizationHandle": None,
            "pulse:infoscienceOrganizationIdentifier": None,
            "uuid": "00000000-0000-0000-0000-000000000000",
        },
    }


def test_stamps_handle_when_github_says_organization() -> None:
    provider = _StubGitHubProvider(
        lookups={"10xGenomics": {"login": "10xGenomics", "type": "Organization"}},
    )
    org = _org_with_at_name("@10xGenomics")
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    orgs = result.entities["organizations"]
    assert len(orgs) == 1
    # v3.0.0: stamped in canonical URL form so it passes the strict
    # `^https://github\.com/…` pattern (bare handle got the org excluded).
    assert orgs[0]["pulse:githubOrganizationHandle"] == "https://github.com/10xGenomics"
    assert (
        orgs[0]["identifiers"]["pulse:githubOrganizationHandle"]
        == "https://github.com/10xGenomics"
    )
    assert orgs[0]["schema:name"] == "10xGenomics"  # leading @ stripped
    assert any("Stamped pulse:githubOrganizationHandle='10xGenomics'" in w for w in warnings)


def test_drops_when_github_says_user() -> None:
    provider = _StubGitHubProvider(
        lookups={"someone": {"login": "someone", "type": "User"}},
    )
    org = _org_with_at_name("@someone")
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    assert result.entities["organizations"] == []
    assert any("Dropped hallucinated organization '@someone'" in w for w in warnings)


def test_drops_when_github_returns_404() -> None:
    provider = _StubGitHubProvider(lookups={})  # any lookup returns {}
    org = _org_with_at_name("@nonexistent")
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, _warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    assert result.entities["organizations"] == []


def test_skips_orgs_already_carrying_a_handle() -> None:
    provider = _StubGitHubProvider(lookups={})
    org = _org_with_at_name("@10xGenomics")
    org["pulse:githubOrganizationHandle"] = "10xGenomics"
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    assert result.entities["organizations"] == [org]
    assert provider.calls == []  # never probed
    assert warnings == []


def test_skips_when_name_is_not_at_handle_shaped() -> None:
    provider = _StubGitHubProvider(lookups={})
    org = _org_with_at_name("Acme Research Group")  # not an @-mention
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    assert result.entities["organizations"] == [org]
    assert provider.calls == []
    assert warnings == []


def test_provider_lookup_failure_keeps_entity() -> None:
    class _Fails(_StubGitHubProvider):
        def get_user(self, login: str) -> dict[str, Any]:
            raise RuntimeError("boom")

    provider = _Fails(lookups={})
    org = _org_with_at_name("@10xGenomics")
    reconciled = ReconciledEntities(entities={"organizations": [org]})

    result, warnings = validate_org_github_handles(
        reconciled,
        ProviderSet(github=provider),
    )

    assert result.entities["organizations"] == [org]
    assert warnings == []  # informational only via logger


def test_stage_keeps_the_event_loop_responsive_during_lookups() -> None:
    """The GitHub lookups run off the loop that serves concurrent requests.

    Observed live: one dropped connect held this stage, and with it every
    other extraction and job poll, for 136 s. Runs the stage as
    `/v2/extract` does, through `run_pipeline`.
    """
    request_marker = ContextVar("request_marker", default=None)

    async def exercise() -> tuple[PipelineState, list[tuple[bool, str | None]]]:
        loop = asyncio.get_running_loop()
        observations: list[tuple[bool, str | None]] = []

        class _Blocking(_StubGitHubProvider):
            def get_user(self, login: str) -> dict[str, Any]:
                # On the loop thread this callback cannot run until we
                # return, so the wait times out; off the loop it runs at once.
                released = Event()
                loop.call_soon_threadsafe(released.set)
                observations.append((released.wait(1), request_marker.get()))
                return super().get_user(login)

        provider = _Blocking(
            lookups={"10xGenomics": {"login": "10xGenomics", "type": "Organization"}},
        )
        state = PipelineState(
            run_id="run-1",
            classification=classify_github_url(
                "https://github.com/acme/widget",
                probe_accounts=False,
            ),
            runtime=AgentRuntime.RULE_BASED,
            providers=ProviderSet(github=provider),
            reconciled=ReconciledEntities(
                entities={"organizations": [_org_with_at_name("@10xGenomics")]},
            ),
        )
        request_marker.set("request-1")
        stages = [
            s for s in RECONCILED_CHAIN if s.name == "validate_org_github_handles"
        ]
        await run_pipeline(state, stages)
        return state, observations

    state, observations = asyncio.run(exercise())

    assert observations == [(True, "request-1")]
    assert any(
        "Stamped pulse:githubOrganizationHandle='10xGenomics'" in w
        for w in state.warnings
    )
