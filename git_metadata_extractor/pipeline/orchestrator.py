from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
from copy import deepcopy
from time import perf_counter
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from git_metadata_extractor.models import InternalModel
from git_metadata_extractor.observation.evidence import activity, observe_providers
from git_metadata_extractor.observation.run_report import observe_stage, record_skipped

logger = logging.getLogger(__name__)

_HEARTBEAT_INTERVAL_SECONDS = 30.0

from git_metadata_extractor.agents import (
    AgentRuntime,
    AgentRuntimeRegistry,
    ArticleAgentV2,
    ContributionAgentV2,
    LLMArticleAgentV2,
    LLMContextSummaryAgentV2,
    LLMContributionAgentV2,
    LLMMembershipAgentV2,
    LLMOrganizationAgentV2,
    LLMPersonAgentV2,
    LLMRepositoryAgentV2,
    MembershipAgentV2,
    OrganizationAgentV2,
    PersonAgentV2,
    ProviderSet,
    RepositoryAgentV2,
    TypedEntityBuckets,
    infer_entity_bucket,
    parse_agent_runtime,
    with_retry,
)
from git_metadata_extractor.agents.llm.prompt_context import (
    UPSTREAM_STAGE_OUTPUTS_JSON_CONTEXT_KEY,
    USER_PROMPT_APPENDIX_CONTEXT_KEY,
)
from git_metadata_extractor.agents.models import AgentResult
from git_metadata_extractor.canonicalization.github import split_github_handle_list
from git_metadata_extractor.canonicalization.string_utils import normalize_string
from git_metadata_extractor.pipeline.models import (
    AgentGroup,
    ExecutionPlan,
    PipelineResult,
    Stage,
)
from git_metadata_extractor.pipeline.stages import ContextBundle, gather_context
from git_metadata_extractor.pipeline.stages.context_gather import (
    should_expand_owned_repos,
)
from git_metadata_extractor.providers.detection.models import GitHubURLClassification

if TYPE_CHECKING:
    from git_metadata_extractor.agents.contracts import RuntimeAgent
    from git_metadata_extractor.providers.cache import ProviderCache

ContextGatherer = Callable[
    [str, GitHubURLClassification, ProviderSet],
    ContextBundle | Awaitable[ContextBundle],
]
AgentRunner = Callable[
    [dict[str, Any], ProviderSet],
    AgentResult | Awaitable[AgentResult] | dict[str, Any] | Awaitable[dict[str, Any]],
]
SleepCallable = Callable[[float], Awaitable[None]]

STAGE_CONTEXT_GATHER = "context_gather"
STAGE_CONTEXT_SUMMARY_AGENT = "context_summary_agent"
STAGE_REPO_AGENT = "repo_agent"
STAGE_PERSON_AGENT = "person_agent"
STAGE_ORG_AGENT = "org_agent"
STAGE_ARTICLE_AGENT = "article_agent"
STAGE_MEMBERSHIP_AGENT = "membership_agent"
STAGE_CONTRIBUTION_AGENT = "contribution_agent"
STAGE_PERSON_AGENTS = "person_agents"
STAGE_REPO_AGENTS = "repo_agents"
STAGE_ORG_AGENTS = "org_agents"
STAGE_ARTICLE_AGENTS = "article_agents"
STAGE_MEMBERSHIP_AGENTS = "membership_agents"
STAGE_CONTRIBUTION_AGENTS = "contribution_agents"
STAGE_AGENTS = "agents"
GITHUB_LOGIN_PATTERN = re.compile(r"^[A-Za-z\d](?:[A-Za-z\d]|-(?=[A-Za-z\d])){0,38}$")
VALIDATION_WARNING_PREFIX = "Validation warning at"
COMPILED_CONTEXT_PROMPT_BLOCK_HEADER = "## Compiled Source Summary"

# Fan-out caps for the user/organization flows. Each owned repo triggers
# a gimie clone-and-parse round-trip (~10-30s per repo), so an org with
# 100 repos can easily blow past any reasonable HTTP timeout. When the
# real count exceeds the cap we keep the first N (GitHub's default
# ordering is by `pushed_at`, so this approximates "most active") and
# emit a warning naming the dropped count so the consumer knows the
# graph is partial. Both caps are env-tunable; set 0 to disable
# capping entirely.
#
# Note that the fan-out cap is now a *secondary* guard — by default the
# user/org flows emit owned repos as `@id` references in `pulse:owns`
# WITHOUT materialising each as a full `schema:SoftwareSourceCode`
# entity (see `should_expand_owned_repos`). The cap only kicks in when
# expansion is explicitly turned on via `V2_EXPAND_OWNED_REPOS=true`.
_DEFAULT_MAX_REPO_FANOUT_ORG = 25
_DEFAULT_MAX_REPO_FANOUT_USER = 50


def _resolve_repo_fanout_cap(detected_type: str) -> int:
    if detected_type == "organization":
        raw = os.getenv("V2_MAX_REPO_FANOUT_ORG")
        default = _DEFAULT_MAX_REPO_FANOUT_ORG
    elif detected_type == "user":
        raw = os.getenv("V2_MAX_REPO_FANOUT_USER")
        default = _DEFAULT_MAX_REPO_FANOUT_USER
    else:
        return 0
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(0, value)


PLAN_BY_TYPE: dict[str, list[str]] = {
    "repository": [
        STAGE_CONTEXT_GATHER,
        STAGE_REPO_AGENT,
        STAGE_PERSON_AGENTS,
        STAGE_ORG_AGENTS,
        STAGE_ARTICLE_AGENTS,
        STAGE_MEMBERSHIP_AGENTS,
        STAGE_CONTRIBUTION_AGENTS,
    ],
    "user": [
        STAGE_CONTEXT_GATHER,
        STAGE_PERSON_AGENT,
        STAGE_REPO_AGENTS,
        STAGE_ORG_AGENTS,
        STAGE_ARTICLE_AGENTS,
        STAGE_MEMBERSHIP_AGENTS,
        STAGE_CONTRIBUTION_AGENTS,
    ],
    "organization": [
        STAGE_CONTEXT_GATHER,
        STAGE_ORG_AGENT,
        STAGE_PERSON_AGENTS,
        STAGE_REPO_AGENTS,
        STAGE_ARTICLE_AGENTS,
        STAGE_MEMBERSHIP_AGENTS,
        STAGE_CONTRIBUTION_AGENTS,
    ],
}
ROOT_STAGE_BY_DETECTED_TYPE: dict[str, str] = {
    "repository": STAGE_REPO_AGENT,
    "user": STAGE_PERSON_AGENT,
    "organization": STAGE_ORG_AGENT,
}


class _StageWorkItem(InternalModel):
    result_key: str
    runner_key: str
    context: dict[str, Any]


async def _maybe_await(value: Any) -> Any:
    if hasattr(value, "__await__"):
        return await value
    return value


def _append_unique(items: list[str], message: str) -> None:
    if message and message not in items:
        items.append(message)


def _deduplicate(values: list[str]) -> list[str]:
    deduplicated: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not value or value in seen:
            continue
        deduplicated.append(value)
        seen.add(value)
    return deduplicated


def _to_detected_type(value: Any) -> str:
    if hasattr(value, "value"):
        return str(value.value)
    return str(value)


def _is_valid_github_login(candidate: Any) -> bool:
    return isinstance(candidate, str) and bool(
        GITHUB_LOGIN_PATTERN.fullmatch(candidate.strip()),
    )


def _strip_raw_repository_material(repository_context: dict[str, Any]) -> None:
    repository_context.pop("readme_content", None)
    repository_context.pop("gimie_jsonld", None)
    repository_context.pop("repository_files", None)
    repository_context.pop("files", None)


def _compiled_context_prompt_appendix(
    *,
    existing_appendix: str | None,
    summary_markdown: str | None,
) -> str | None:
    summary = summary_markdown.strip() if isinstance(summary_markdown, str) else ""
    if not summary:
        return existing_appendix

    summary_block = f"{COMPILED_CONTEXT_PROMPT_BLOCK_HEADER}\n{summary}"
    if isinstance(existing_appendix, str) and existing_appendix.strip():
        return f"{existing_appendix}\n\n{summary_block}"
    return summary_block


class PipelineOrchestrator:
    """Coordinates stage execution for repository, user, and organization flows."""

    def __init__(  # noqa: PLR0913
        self,
        *,
        context_gatherer: ContextGatherer = gather_context,
        repository_agent: RepositoryAgentV2 | None = None,
        person_agent: PersonAgentV2 | None = None,
        organization_agent: OrganizationAgentV2 | None = None,
        article_agent: ArticleAgentV2 | None = None,
        membership_agent: MembershipAgentV2 | None = None,
        contribution_agent: ContributionAgentV2 | None = None,
        llm_repository_agent: RuntimeAgent | None = None,
        llm_person_agent: RuntimeAgent | None = None,
        llm_organization_agent: RuntimeAgent | None = None,
        llm_context_summary_agent: RuntimeAgent | None = None,
        llm_article_agent: RuntimeAgent | None = None,
        llm_membership_agent: RuntimeAgent | None = None,
        llm_contribution_agent: RuntimeAgent | None = None,
        agent_registry: AgentRuntimeRegistry | None = None,
        agent_runners: dict[str, AgentRunner] | None = None,
        retry_max_retries: int = 3,
        retry_backoff_base: float = 0.0,
        retry_sleep_func: SleepCallable | None = None,
        max_concurrent_agents: int = 8,
        include_upstream_stage_outputs_in_prompt: bool = True,
        user_prompt_appendix: str | None = None,
        cache: ProviderCache | None = None,
        plans_by_type: dict[str, list[str]] | None = None,
    ) -> None:
        """Initialize stage runners and runtime-aware routing infrastructure."""

        self._context_gatherer = context_gatherer
        self._plans_by_type = deepcopy(plans_by_type) if plans_by_type is not None else PLAN_BY_TYPE
        self._repository_agent = repository_agent or RepositoryAgentV2()
        self._person_agent = person_agent or PersonAgentV2()
        self._organization_agent = organization_agent or OrganizationAgentV2()
        self._article_agent = article_agent or ArticleAgentV2()
        self._membership_agent = membership_agent or MembershipAgentV2()
        self._contribution_agent = contribution_agent or ContributionAgentV2()
        self._llm_repository_agent = llm_repository_agent or LLMRepositoryAgentV2(cache=cache)
        self._llm_person_agent = llm_person_agent or LLMPersonAgentV2(cache=cache)
        self._llm_organization_agent = (
            llm_organization_agent or LLMOrganizationAgentV2(cache=cache)
        )
        self._llm_context_summary_agent = (
            llm_context_summary_agent or LLMContextSummaryAgentV2(cache=cache)
        )
        self._llm_article_agent = llm_article_agent or LLMArticleAgentV2(cache=cache)
        self._llm_membership_agent = llm_membership_agent or LLMMembershipAgentV2(cache=cache)
        self._llm_contribution_agent = (
            llm_contribution_agent or LLMContributionAgentV2(cache=cache)
        )

        self._rule_based_runners: dict[str, AgentRunner] = {
            STAGE_REPO_AGENT: self._repository_agent.run,
            STAGE_PERSON_AGENT: self._person_agent.run,
            STAGE_ORG_AGENT: self._organization_agent.run,
            STAGE_ARTICLE_AGENT: self._article_agent.run,
            STAGE_MEMBERSHIP_AGENT: self._membership_agent.run,
            STAGE_CONTRIBUTION_AGENT: self._contribution_agent.run,
        }
        if agent_runners:
            self._rule_based_runners.update(agent_runners)

        self._agent_registry = agent_registry or AgentRuntimeRegistry(
            rule_based_runners=self._rule_based_runners,
            llm_repository_agent=self._llm_repository_agent,
            llm_person_agent=self._llm_person_agent,
            llm_organization_agent=self._llm_organization_agent,
            llm_article_agent=self._llm_article_agent,
            llm_membership_agent=self._llm_membership_agent,
            llm_contribution_agent=self._llm_contribution_agent,
        )
        if agent_registry and agent_runners:
            for stage_key, runner in agent_runners.items():
                self._agent_registry.register_rule_runner(stage_key, runner)

        self._retry_max_retries = retry_max_retries
        self._retry_backoff_base = retry_backoff_base
        self._retry_sleep_func = retry_sleep_func
        self._max_concurrent_agents = max_concurrent_agents
        self._include_upstream_stage_outputs_in_prompt = (
            include_upstream_stage_outputs_in_prompt
        )
        self._user_prompt_appendix = user_prompt_appendix

    @property
    def max_concurrent_agents(self) -> int:
        return self._max_concurrent_agents

    def get_execution_plan(self, detected_type: str) -> ExecutionPlan:
        normalized_type = _to_detected_type(detected_type)
        stage_names = self._plans_by_type.get(normalized_type)
        if stage_names is None:
            raise ValueError

        stages: list[Stage] = []
        for index, stage_name in enumerate(stage_names):
            depends_on = [stage_names[index - 1]] if index > 0 else []
            stages.append(
                Stage(
                    name=stage_name,
                    groups=[self._build_group(stage_name)],
                    depends_on=depends_on,
                ),
            )

        plan = ExecutionPlan(detected_type=normalized_type, stages=stages)
        if plan.has_circular_dependencies():
            raise ValueError
        return plan

    async def execute(  # noqa: C901, PLR0915
        self,
        plan: ExecutionPlan,
        providers: ProviderSet,
        context: dict[str, Any],
    ) -> PipelineResult:
        """Execute an orchestration plan and aggregate stage outputs."""

        started_at = perf_counter()
        providers = observe_providers(providers)
        stages_completed: list[str] = []
        warnings: list[str] = []
        errors: list[str] = []
        agent_results: dict[str, AgentResult] = {}

        runtime_context = dict(context)
        run_id = runtime_context.get("run_id") if isinstance(runtime_context.get("run_id"), str) else None
        runtime_context["run_id"] = run_id
        pipeline_outputs: dict[str, dict[str, Any]] = {}
        pipeline_agent_results: dict[str, AgentResult] = {}
        runtime_context["pipeline_agent_results"] = dict(pipeline_agent_results)

        for stage in plan.stages:
            with observe_stage(
                stage.name, phase="generation",
                snapshot=lambda: [result.data for result in agent_results.values()],
            ) as report_stage:
                if stage.name == STAGE_CONTEXT_GATHER:
                    stage_started_at = perf_counter()
                    url_info = self._require_url_info(runtime_context)
                    with activity("context_gather", kind="retrieval"):
                        context_bundle = await _maybe_await(
                            self._context_gatherer(plan.detected_type, url_info, providers),
                        )
                    runtime_context["context_bundle"] = context_bundle
                    runtime_context["gathered_context"] = context_bundle.context
                    runtime_context["pipeline_outputs"] = dict(pipeline_outputs)
                    for warning in context_bundle.warnings:
                        _append_unique(warnings, warning)
                    logger.info(
                        "%s: warnings=%d context_keys=%s in %.2fs",
                        STAGE_CONTEXT_GATHER,
                        len(context_bundle.warnings),
                        sorted(context_bundle.context.keys()),
                        perf_counter() - stage_started_at,
                    )

                    runtime_mode = parse_agent_runtime(
                        runtime_context.get("agent_runtime"),
                        default=AgentRuntime.RULE_BASED,
                        field_name="agent_runtime",
                    )
                    if runtime_mode == AgentRuntime.LLM:
                        with observe_stage(
                            STAGE_CONTEXT_SUMMARY_AGENT, phase="generation",
                        ) as summary_report:
                            summary_context = {
                                "detected_type": plan.detected_type,
                                "source_url": runtime_context.get("source_url"),
                                "gathered_context": deepcopy(context_bundle.context),
                            }
                            try:
                                summary_result = await with_retry(
                                    self._llm_context_summary_agent.run,
                                    context=summary_context,
                                    providers=providers,
                                    max_retries=self._retry_max_retries,
                                    backoff_base=self._retry_backoff_base,
                                    sleep_func=self._retry_sleep_func,
                                    invalid_result_checker=None,
                                )
                            except Exception as exc:  # noqa: BLE001
                                if summary_report is not None:
                                    summary_report.status = "failed"
                                    summary_report.reason = "execution_error"
                                    summary_report.error_type = type(exc).__name__
                                if report_stage is not None:
                                    report_stage.status = "partial"
                                    report_stage.reason = "context_summary_failed"
                                _append_unique(
                                    warnings,
                                    (
                                        "context_summary_agent execution failed; "
                                        f"continuing without compiled summary: {exc}"
                                    ),
                                )
                            else:
                                if summary_report is not None and summary_result.is_partial:
                                    summary_report.status = "partial"
                                    summary_report.reason = "partial_agent_results"
                                for warning in summary_result.warnings:
                                    _append_unique(
                                        warnings,
                                        f"{STAGE_CONTEXT_SUMMARY_AGENT}: {warning}",
                                    )
                                if summary_result.is_partial and summary_result.failure_reason:
                                    _append_unique(
                                        warnings,
                                        (
                                            "context_summary_agent returned partial output: "
                                            f"{summary_result.failure_reason}"
                                        ),
                                    )
                                compiled_summary = summary_result.data.get("summary_markdown")
                                if isinstance(compiled_summary, str) and compiled_summary.strip():
                                    runtime_context["compiled_context_markdown"] = compiled_summary
                                    gathered_context = runtime_context.get("gathered_context")
                                    if isinstance(gathered_context, dict):
                                        gathered_context["compiled_context_markdown"] = compiled_summary
                                        runtime_context["gathered_context"] = gathered_context
                                else:
                                    if summary_report is not None:
                                        summary_report.status = "partial"
                                        summary_report.reason = "empty_summary"
                                    _append_unique(
                                        warnings,
                                        (
                                            "context_summary_agent returned an empty summary; "
                                            "downstream LLM agents will use default prompt context only"
                                        ),
                                    )
                    else:
                        record_skipped(
                            STAGE_CONTEXT_SUMMARY_AGENT, phase="generation", reason="runtime_disabled",
                        )
                    stages_completed.append(stage.name)
                    continue

                work_items = self._build_work_items(stage.name, plan.detected_type, runtime_context)
                # Drain any fanout-cap warnings that `_build_work_items`
                # stashed on the runtime_context (e.g. when we trimmed an
                # 88-repo org down to the configured cap).
                fanout_warnings = runtime_context.pop("_fanout_warnings", None)
                if isinstance(fanout_warnings, list):
                    for warning in fanout_warnings:
                        _append_unique(warnings, str(warning))
                if stage.name == STAGE_PERSON_AGENTS and work_items:
                    work_items, pre_stage_warnings = await self._filter_person_work_items(
                        work_items,
                        providers,
                    )
                    for warning in pre_stage_warnings:
                        _append_unique(warnings, warning)
                elif stage.name == STAGE_ORG_AGENTS and work_items:
                    work_items, pre_stage_warnings = await self._filter_org_work_items(
                        work_items,
                        providers,
                    )
                    for warning in pre_stage_warnings:
                        _append_unique(warnings, warning)
                logger.info(
                    "[%s] starting — %d item(s)",
                    stage.name,
                    len(work_items),
                )
                if not work_items:
                    if report_stage is not None:
                        report_stage.status = "skipped"
                        report_stage.reason = "no_work_items"
                    logger.info("[%s] skipped — no items", stage.name)
                    stages_completed.append(stage.name)
                    continue

                stage_started_at = perf_counter()
                stage_results, stage_warnings, stage_errors = await self._execute_stage(
                    stage_name=stage.name,
                    work_items=work_items,
                    runtime_context=runtime_context,
                    pipeline_outputs=pipeline_outputs,
                    providers=providers,
                    detected_type=plan.detected_type,
                )
                logger.info(
                    "[%s] done — %d result(s), %d error(s) in %.1fs",
                    stage.name,
                    len(stage_results),
                    len(stage_errors),
                    perf_counter() - stage_started_at,
                )

                if report_stage is not None and (stage_errors or any(
                    result.is_partial for result in stage_results.values()
                )):
                    report_stage.status = "partial" if stage_results else "failed"
                    report_stage.reason = "agent_errors" if stage_errors else "partial_agent_results"

                runtime_mode = parse_agent_runtime(
                    runtime_context.get("agent_runtime"),
                    default=AgentRuntime.RULE_BASED,
                    field_name="agent_runtime",
                )
                if (
                    runtime_mode == AgentRuntime.LLM
                    and stage.name == ROOT_STAGE_BY_DETECTED_TYPE.get(plan.detected_type)
                    and stage_errors
                ):
                    # LLM mode intentionally hard-fails root-stage errors without fallback.
                    detected_label = {
                        "repository": "repository",
                        "user": "user",
                        "organization": "organization",
                    }.get(plan.detected_type, plan.detected_type)
                    message = (
                        f"LLM {detected_label} runtime failed without fallback: "
                        f"{stage_errors[0]}"
                    )
                    raise RuntimeError(message)

                for key, value in stage_results.items():
                    agent_results[key] = value
                    pipeline_outputs[key] = value.data
                    pipeline_agent_results[key] = value
                    runtime_context["pipeline_outputs"] = dict(pipeline_outputs)
                    runtime_context["pipeline_agent_results"] = dict(pipeline_agent_results)

                for warning in stage_warnings:
                    _append_unique(warnings, warning)
                for error in stage_errors:
                    _append_unique(errors, error)

                stages_completed.append(stage.name)

        duration_ms = int((perf_counter() - started_at) * 1000)
        return PipelineResult(
            stages_completed=stages_completed,
            agent_results=agent_results,
            gathered_context=deepcopy(runtime_context.get("gathered_context", {}))
            if isinstance(runtime_context.get("gathered_context"), dict)
            else {},
            warnings=warnings,
            errors=errors,
            duration_ms=duration_ms,
        )

    @staticmethod
    def _build_group(stage_name: str) -> AgentGroup:  # noqa: PLR0911
        if stage_name in {
            STAGE_CONTEXT_GATHER,
            STAGE_REPO_AGENT,
            STAGE_PERSON_AGENT,
            STAGE_ORG_AGENT,
        }:
            return AgentGroup(
                name=stage_name,
                agent_keys=[stage_name],
            )
        if stage_name == STAGE_PERSON_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_PERSON_AGENT],
            )
        if stage_name == STAGE_REPO_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_REPO_AGENT],
            )
        if stage_name == STAGE_ORG_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_ORG_AGENT],
            )
        if stage_name == STAGE_ARTICLE_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_ARTICLE_AGENT],
            )
        if stage_name == STAGE_MEMBERSHIP_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_MEMBERSHIP_AGENT],
            )
        if stage_name == STAGE_CONTRIBUTION_AGENTS:
            return AgentGroup(
                name=stage_name,
                agent_keys=[STAGE_CONTRIBUTION_AGENT],
            )
        return AgentGroup(name=stage_name, agent_keys=[])

    @staticmethod
    def _require_url_info(context: dict[str, Any]) -> GitHubURLClassification:
        url_info = context.get("url_info")
        if isinstance(url_info, GitHubURLClassification):
            return url_info
        raise ValueError

    @staticmethod
    def _strip_raw_material_for_llm(item_context: dict[str, Any]) -> None:
        repository_context = item_context.get("repository_context")
        if isinstance(repository_context, dict):
            _strip_raw_repository_material(repository_context)

        user_context = item_context.get("user_context")
        if isinstance(user_context, dict):
            repository_contexts = user_context.get("repository_contexts")
            if isinstance(repository_contexts, dict):
                for context in repository_contexts.values():
                    if isinstance(context, dict):
                        _strip_raw_repository_material(context)

        organization_context = item_context.get("organization_context")
        if isinstance(organization_context, dict):
            repository_contexts = organization_context.get("repository_contexts")
            if isinstance(repository_contexts, dict):
                for context in repository_contexts.values():
                    if isinstance(context, dict):
                        _strip_raw_repository_material(context)

    async def _execute_stage(  # noqa: PLR0913
        self,
        *,
        stage_name: str,
        work_items: list[_StageWorkItem],
        runtime_context: dict[str, Any],
        pipeline_outputs: dict[str, dict[str, Any]],
        providers: ProviderSet,
        detected_type: str,
    ) -> tuple[dict[str, AgentResult], list[str], list[str]]:
        """Run all work items for a stage and collect result envelopes."""

        stage_warnings: list[str] = []
        stage_errors: list[str] = []
        stage_results: dict[str, AgentResult] = {}

        total_items = len(work_items)
        done_counter = [0]
        semaphore = asyncio.Semaphore(self._max_concurrent_agents)

        async def _heartbeat(key: str, started_at: float) -> None:
            try:
                while True:
                    await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
                    elapsed = perf_counter() - started_at
                    logger.info(
                        "[%s] %s — still running (elapsed=%.0fs)",
                        stage_name,
                        key,
                        elapsed,
                    )
            except asyncio.CancelledError:
                return

        async def _run_item(
            index_one_based: int,
            work_item: _StageWorkItem,
        ) -> tuple[str, AgentResult]:
            runtime_mode = parse_agent_runtime(
                runtime_context.get("agent_runtime"),
                default=AgentRuntime.RULE_BASED,
                field_name="agent_runtime",
            )
            # Select runner by runtime and stage.
            runner = self._agent_registry.resolve_runner(
                stage_key=work_item.runner_key,
                runtime=runtime_mode,
                detected_type=detected_type,
            )

            item_context = {
                **runtime_context,
                **work_item.context,
                "stage_name": stage_name,
                "pipeline_outputs": dict(pipeline_outputs),
            }
            if runtime_mode == AgentRuntime.LLM:
                self._strip_raw_material_for_llm(item_context)

            include_upstream_outputs = runtime_context.get(
                "include_upstream_stage_outputs_in_prompt",
            )
            if not isinstance(include_upstream_outputs, bool):
                include_upstream_outputs = self._include_upstream_stage_outputs_in_prompt
            if include_upstream_outputs and pipeline_outputs:
                item_context[UPSTREAM_STAGE_OUTPUTS_JSON_CONTEXT_KEY] = json.dumps(
                    pipeline_outputs,
                    ensure_ascii=True,
                    sort_keys=True,
                )

            prompt_appendix = runtime_context.get("user_prompt_appendix")
            if not isinstance(prompt_appendix, str):
                prompt_appendix = self._user_prompt_appendix
            if runtime_mode == AgentRuntime.LLM:
                prompt_appendix = _compiled_context_prompt_appendix(
                    existing_appendix=prompt_appendix,
                    summary_markdown=runtime_context.get("compiled_context_markdown"),
                )
            if isinstance(prompt_appendix, str) and prompt_appendix.strip():
                item_context[USER_PROMPT_APPENDIX_CONTEXT_KEY] = prompt_appendix

            async def _run_with_retry(
                agent_context: dict[str, Any],
                agent_providers: ProviderSet,
            ) -> AgentResult:
                invalid_result_checker = self._invalid_result_checker_for_runner(
                    work_item.runner_key,
                )
                return await with_retry(
                    runner,
                    context=agent_context,
                    providers=agent_providers,
                    max_retries=self._retry_max_retries,
                    backoff_base=self._retry_backoff_base,
                    sleep_func=self._retry_sleep_func,
                    invalid_result_checker=invalid_result_checker,
                )

            async with semaphore:
                item_started_at = perf_counter()
                logger.info(
                    "[%s] (%d/%d) %s — started",
                    stage_name,
                    index_one_based,
                    total_items,
                    work_item.result_key,
                )
                heartbeat_task = asyncio.create_task(
                    _heartbeat(work_item.result_key, item_started_at),
                )
                try:
                    result = await _maybe_await(
                        _run_with_retry(item_context, providers),
                    )
                finally:
                    heartbeat_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await heartbeat_task
                done_counter[0] += 1
                logger.info(
                    "[%s] (%d/%d done) %s — finished in %.1fs",
                    stage_name,
                    done_counter[0],
                    total_items,
                    work_item.result_key,
                    perf_counter() - item_started_at,
                )
            return work_item.result_key, result

        gathered = await asyncio.gather(
            *(
                _run_item(index + 1, item)
                for index, item in enumerate(work_items)
            ),
            return_exceptions=True,
        )

        for index, result in enumerate(gathered):
            work_item = work_items[index]
            if isinstance(result, BaseException):
                message = f"{work_item.result_key} execution failed: {result}"
                _append_unique(stage_errors, message)
                stage_results[work_item.result_key] = AgentResult(
                    data={},
                    warnings=[message],
                    raw_output={},
                    is_partial=True,
                    failure_reason=str(result),
                    stats={"attempts": 1, "retry_count": 0, "backoff_schedule": []},
                )
                continue

            result_key, agent_result = result
            stage_results[result_key] = agent_result
            for warning in agent_result.warnings:
                _append_unique(stage_warnings, f"{result_key}: {warning}")
            if agent_result.is_partial and agent_result.failure_reason:
                _append_unique(
                    stage_errors,
                    f"{result_key}: {agent_result.failure_reason}",
                )

        return stage_results, stage_warnings, stage_errors

    @staticmethod
    def _invalid_result_checker_for_runner(
        runner_key: str,
    ) -> Callable[[AgentResult], str | None] | None:
        if runner_key not in {
            STAGE_ARTICLE_AGENT,
            STAGE_MEMBERSHIP_AGENT,
            STAGE_CONTRIBUTION_AGENT,
        }:
            return None

        def _class_stage_checker(result: AgentResult) -> str | None:
            if result.is_partial:
                return result.failure_reason or "Agent returned partial result"

            for warning in result.warnings:
                if warning.startswith(VALIDATION_WARNING_PREFIX):
                    return "Agent output did not satisfy permissive validation"

            if not isinstance(result.data, dict):
                return "Agent returned invalid data payload"

            # Empty payloads are valid for class-stage fanout agents.
            return None

        return _class_stage_checker

    def _build_work_items(  # noqa: PLR0911
        self,
        stage_name: str,
        detected_type: str,
        runtime_context: dict[str, Any],
    ) -> list[_StageWorkItem]:
        normalized_type = _to_detected_type(detected_type)
        if stage_name == STAGE_REPO_AGENT and normalized_type == "repository":
            root_context = self._repository_root_context(runtime_context)
            root_context["agent_is_root"] = True
            return [
                _StageWorkItem(
                    result_key=STAGE_REPO_AGENT,
                    runner_key=STAGE_REPO_AGENT,
                    context=root_context,
                ),
            ]

        if stage_name == STAGE_PERSON_AGENT and normalized_type == "user":
            root_context = self._person_root_context(runtime_context)
            root_context["agent_is_root"] = True
            return [
                _StageWorkItem(
                    result_key=STAGE_PERSON_AGENT,
                    runner_key=STAGE_PERSON_AGENT,
                    context=root_context,
                ),
            ]

        if stage_name == STAGE_ORG_AGENT and normalized_type == "organization":
            root_context = self._organization_root_context(runtime_context)
            root_context["agent_is_root"] = True
            return [
                _StageWorkItem(
                    result_key=STAGE_ORG_AGENT,
                    runner_key=STAGE_ORG_AGENT,
                    context=root_context,
                ),
            ]

        if stage_name == STAGE_PERSON_AGENTS:
            person_contexts = self._person_fanout_contexts(runtime_context, normalized_type)
            return [
                _StageWorkItem(
                    result_key=f"{STAGE_PERSON_AGENT}:{context['username']}",
                    runner_key=STAGE_PERSON_AGENT,
                    context=context,
                )
                for context in person_contexts
            ]

        if stage_name == STAGE_REPO_AGENTS:
            repo_contexts = self._repository_fanout_contexts(runtime_context, normalized_type)
            return [
                _StageWorkItem(
                    result_key=f"{STAGE_REPO_AGENT}:{context['full_name']}",
                    runner_key=STAGE_REPO_AGENT,
                    context=context,
                )
                for context in repo_contexts
            ]

        if stage_name == STAGE_ORG_AGENTS:
            org_contexts = self._organization_fanout_contexts(runtime_context, normalized_type)
            return [
                _StageWorkItem(
                    result_key=f"{STAGE_ORG_AGENT}:{context['org_name']}",
                    runner_key=STAGE_ORG_AGENT,
                    context=context,
                )
                for context in org_contexts
            ]

        if stage_name == STAGE_ARTICLE_AGENTS:
            article_contexts = self._article_fanout_contexts(runtime_context, normalized_type)
            return [
                _StageWorkItem(
                    result_key=f"{STAGE_ARTICLE_AGENT}:{context['article_seed']}",
                    runner_key=STAGE_ARTICLE_AGENT,
                    context=context,
                )
                for context in article_contexts
            ]

        if stage_name == STAGE_MEMBERSHIP_AGENTS:
            membership_contexts = self._membership_fanout_contexts(
                runtime_context,
                normalized_type,
            )
            return [
                _StageWorkItem(
                    result_key=f"{STAGE_MEMBERSHIP_AGENT}:{context['membership_seed']}",
                    runner_key=STAGE_MEMBERSHIP_AGENT,
                    context=context,
                )
                for context in membership_contexts
            ]

        if stage_name == STAGE_CONTRIBUTION_AGENTS:
            contribution_contexts = self._contribution_fanout_contexts(
                runtime_context,
                normalized_type,
            )
            return [
                _StageWorkItem(
                    result_key=(
                        f"{STAGE_CONTRIBUTION_AGENT}:"
                        f"{context['target_person']['id']}_"
                        f"{context['contribution_seed']}"
                    ),
                    runner_key=STAGE_CONTRIBUTION_AGENT,
                    context=context,
                )
                for context in contribution_contexts
            ]

        return []

    @staticmethod
    async def _filter_person_work_items(
        work_items: list[_StageWorkItem],
        providers: ProviderSet,
    ) -> tuple[list[_StageWorkItem], list[str]]:
        filtered_items: list[_StageWorkItem] = []
        warnings: list[str] = []
        account_type_by_username: dict[str, str | None] = {}

        for work_item in work_items:
            username = work_item.context.get("username")
            if not isinstance(username, str) or not username:
                filtered_items.append(work_item)
                continue

            account_type_hint = work_item.context.get("account_type_hint")
            if isinstance(account_type_hint, str) and account_type_hint.lower() == "organization":
                _append_unique(
                    warnings,
                    (
                        "Skipping person fanout for GitHub organization account: "
                        f"{username}"
                    ),
                )
                continue

            if username not in account_type_by_username:
                account_type: str | None = None
                try:
                    github_user = await asyncio.to_thread(providers.github.get_user, username)
                except Exception:  # noqa: BLE001
                    github_user = {}
                if isinstance(github_user, dict):
                    raw_type = github_user.get("type") or github_user.get(
                        "account_type",
                    )
                    if isinstance(raw_type, str) and raw_type:
                        account_type = raw_type.lower()
                account_type_by_username[username] = account_type

            if account_type_by_username.get(username) == "organization":
                _append_unique(
                    warnings,
                    (
                        "Skipping person fanout for GitHub organization account: "
                        f"{username}"
                    ),
                )
                continue

            filtered_items.append(work_item)

        return filtered_items, warnings

    @staticmethod
    async def _filter_org_work_items(
        work_items: list[_StageWorkItem],
        providers: ProviderSet,
    ) -> tuple[list[_StageWorkItem], list[str]]:
        """Drop work items whose `org_name` is a GitHub User account.

        Mirrors `_filter_person_work_items`: probes `GET /users/{login}`
        (cached) once per handle and skips when `type == "user"`. This
        prevents 4× retry loops in `org_agent` for personal handles
        encoded in `org:hasMembership` composite ids.

        404s and other lookup failures are passed through — the
        downstream `org_agent` will exhaust its retries the same way it
        does today, but only once per truly-unknown handle (not per
        every personal account).
        """
        filtered_items: list[_StageWorkItem] = []
        warnings: list[str] = []
        account_type_by_handle: dict[str, str | None] = {}

        for work_item in work_items:
            org_name = work_item.context.get("org_name")
            if not isinstance(org_name, str) or not org_name:
                filtered_items.append(work_item)
                continue

            if org_name not in account_type_by_handle:
                account_type: str | None = None
                if providers.github is not None:
                    try:
                        github_user = await asyncio.to_thread(providers.github.get_user, org_name)
                    except Exception:  # noqa: BLE001
                        github_user = {}
                    if isinstance(github_user, dict):
                        # GitHub REST returns the field as `type`; v1's
                        # `GitHubUserMetadata` exposes it as `account_type`.
                        # Accept either to stay robust.
                        raw_type = github_user.get("type") or github_user.get(
                            "account_type",
                        )
                        if isinstance(raw_type, str) and raw_type:
                            account_type = raw_type.lower()
                account_type_by_handle[org_name] = account_type

            if account_type_by_handle.get(org_name) == "user":
                _append_unique(
                    warnings,
                    (
                        "Skipping org fanout for GitHub user account: "
                        f"{org_name}"
                    ),
                )
                continue

            filtered_items.append(work_item)

        return filtered_items, warnings

    def _repository_root_context(self, runtime_context: dict[str, Any]) -> dict[str, Any]:
        bundle = runtime_context.get("context_bundle")
        repository_context = (
            bundle.context.get("repository", {})
            if isinstance(bundle, ContextBundle)
            else {}
        )
        full_name = repository_context.get("full_name")
        if not isinstance(full_name, str) or "/" not in full_name:
            url_info = self._require_url_info(runtime_context)
            full_name = f"{url_info.owner}/{url_info.repo or ''}".rstrip("/")
        return {
            "full_name": full_name,
            "source_url": runtime_context.get("source_url"),
            "repository_context": repository_context,
        }

    def _person_root_context(self, runtime_context: dict[str, Any]) -> dict[str, Any]:
        bundle = runtime_context.get("context_bundle")
        user_context = bundle.context.get("user", {}) if isinstance(bundle, ContextBundle) else {}
        # Carry the user's owned-repo list explicitly so the
        # rule-based person_agent populates `pulse:owns` with
        # `<owner>/<repo>` references regardless of whether the
        # downstream fan-out stage expands each repo into a full
        # `schema:SoftwareSourceCode` entity. Mirrors the same
        # plumbing in `_organization_root_context`.
        url_info = self._require_url_info(runtime_context)
        username = user_context.get("username") or url_info.owner
        owned_repos = user_context.get("owned_repos")
        repositories: list[str] = []
        if isinstance(owned_repos, list):
            for repo in owned_repos:
                if not isinstance(repo, str) or not repo:
                    continue
                repositories.append(repo if "/" in repo else f"{username}/{repo}")
        return {
            "username": username,
            "source_url": runtime_context.get("source_url"),
            "user_context": user_context,
            "source_repositories": repositories,
        }

    def _organization_root_context(self, runtime_context: dict[str, Any]) -> dict[str, Any]:
        bundle = runtime_context.get("context_bundle")
        organization_context = (
            bundle.context.get("organization", {})
            if isinstance(bundle, ContextBundle)
            else {}
        )
        # Carry the owned-repo list explicitly so the org_agent
        # populates `pulse:owns` with the `<owner>/<repo>` references
        # regardless of whether the fan-out stage expands each repo
        # into a full `schema:SoftwareSourceCode` entity. Owners can
        # subsequently re-extract any reference via the repository
        # flow if they want the rich metadata.
        owned_repos = organization_context.get("owned_repos")
        url_info = self._require_url_info(runtime_context)
        org_name = organization_context.get("org_name") or url_info.owner
        repositories: list[str] = []
        if isinstance(owned_repos, list):
            for repo in owned_repos:
                if not isinstance(repo, str) or not repo:
                    continue
                repositories.append(repo if "/" in repo else f"{org_name}/{repo}")
        return {
            "org_name": org_name,
            "source_url": runtime_context.get("source_url"),
            "organization_context": organization_context,
            "repositories": repositories,
        }

    def _repository_source_full_name(self, runtime_context: dict[str, Any]) -> str | None:
        bundle = runtime_context.get("context_bundle")
        repository_context = (
            bundle.context.get("repository", {})
            if isinstance(bundle, ContextBundle)
            else {}
        )
        full_name = repository_context.get("full_name")
        if isinstance(full_name, str) and "/" in full_name:
            return full_name

        url_info = self._require_url_info(runtime_context)
        if isinstance(url_info.repo, str) and url_info.repo:
            return f"{url_info.owner}/{url_info.repo}"
        return None

    def _repository_source_repositories(
        self,
        runtime_context: dict[str, Any],
    ) -> list[str]:
        full_name = self._repository_source_full_name(runtime_context)
        return [full_name] if isinstance(full_name, str) and full_name else []

    def _person_fanout_contexts(  # noqa: C901, PLR0912
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        bundle = runtime_context.get("context_bundle")
        if not isinstance(bundle, ContextBundle):
            return []

        usernames: list[str] = []
        account_type_hint_by_username: dict[str, str] = {}
        if detected_type == "repository":
            repository_context = bundle.context.get("repository", {})
            contributors = repository_context.get("contributors", [])
            metadata = repository_context.get("metadata")
            owner = metadata.get("owner") if isinstance(metadata, dict) else None
            owner_login = owner.get("login") if isinstance(owner, dict) else None
            owner_type = owner.get("type") if isinstance(owner, dict) else None
            owner_is_org = isinstance(owner_type, str) and owner_type.lower() == "organization"
            normalized_owner_login = (
                owner_login.strip().casefold()
                if isinstance(owner_login, str) and owner_login.strip()
                else None
            )

            if isinstance(contributors, list):
                for contributor in contributors:
                    login: str | None = None
                    account_type_hint: str | None = None
                    if isinstance(contributor, dict):
                        login = contributor.get("login")
                        contributor_type = contributor.get("type")
                        if isinstance(contributor_type, str) and contributor_type:
                            account_type_hint = contributor_type.lower()
                    elif isinstance(contributor, str) and contributor:
                        login = contributor

                    if not _is_valid_github_login(login):
                        continue
                    normalized_login = str(login).strip()
                    normalized_login_casefold = normalized_login.casefold()

                    if (
                        owner_is_org
                        and isinstance(normalized_owner_login, str)
                        and normalized_login_casefold == normalized_owner_login
                    ):
                        continue

                    usernames.append(normalized_login)
                    if account_type_hint and normalized_login not in account_type_hint_by_username:
                        account_type_hint_by_username[normalized_login] = account_type_hint

            # Materialize a User-account owner as a Person when missing
            # from `contributors` (abandoned repos, empty repos, repos
            # whose owner never committed). Without this, the owner
            # surfaces as a bare-string ref in `pulse:ownedBy` /
            # `schema:author` and triggers SHACL violations because no
            # `schema:Person` entity exists at the inferred id.
            # `_filter_person_work_items` re-checks the type via
            # `get_user`, so an Organization owner that slipped past
            # the `owner_is_org` heuristic still gets pruned later.
            if (
                not owner_is_org
                and isinstance(owner_login, str)
                and _is_valid_github_login(owner_login)
            ):
                normalized_owner = owner_login.strip()
                already_present = any(
                    existing.casefold() == normalized_owner.casefold()
                    for existing in usernames
                )
                if not already_present:
                    usernames.append(normalized_owner)
                    if isinstance(owner_type, str) and owner_type:
                        account_type_hint_by_username.setdefault(
                            normalized_owner, owner_type.lower(),
                        )
        if detected_type == "organization":
            organization_context = bundle.context.get("organization", {})
            members = organization_context.get("members", [])
            if isinstance(members, list):
                usernames.extend(
                    [member for member in members if isinstance(member, str) and member],
                )

        source_repositories = (
            self._repository_source_repositories(runtime_context)
            if detected_type == "repository"
            else []
        )

        # source_repositories drives `pulse:owns` in the rule-based person agent.
        # Only the User-account owner of the repo should claim ownership — every
        # other contributor would be a false positive. Track the eligible login
        # so we can scope the injection at fanout time.
        owner_login_for_source_repos: str | None = None
        if detected_type == "repository" and source_repositories:
            owner_login_for_source_repos = (
                normalized_owner_login if not owner_is_org else None
            )

        # Forward repository context (README, metadata) so person agents can
        # scan it for ORCID identifiers, affiliations, and author credits.
        repository_context_for_person: dict[str, Any] | None = None
        if detected_type == "repository" and isinstance(bundle, ContextBundle):
            raw = bundle.context.get("repository")
            if isinstance(raw, dict) and raw:
                repository_context_for_person = raw

        contexts: list[dict[str, Any]] = []
        for username in _deduplicate(usernames):
            context: dict[str, Any] = {
                "username": username,
                "source_url": runtime_context.get("source_url"),
            }
            account_type_hint = account_type_hint_by_username.get(username)
            if account_type_hint:
                context["account_type_hint"] = account_type_hint
            if source_repositories and (
                owner_login_for_source_repos is not None
                and username.casefold() == owner_login_for_source_repos
            ):
                context["source_repositories"] = list(source_repositories)
            if repository_context_for_person is not None:
                context["repository_context"] = repository_context_for_person
            contexts.append(context)
        return contexts

    def _repository_fanout_contexts(
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        bundle = runtime_context.get("context_bundle")
        if not isinstance(bundle, ContextBundle):
            return []

        owner = self._require_url_info(runtime_context).owner
        full_names: list[str] = []
        repository_contexts_by_full_name: dict[str, dict[str, Any]] = {}
        if detected_type == "user":
            user_context = bundle.context.get("user", {})
            repos = user_context.get("owned_repos", [])
            raw_repository_contexts = user_context.get("repository_contexts")
            if isinstance(raw_repository_contexts, dict):
                repository_contexts_by_full_name = {
                    str(key): value
                    for key, value in raw_repository_contexts.items()
                    if isinstance(key, str) and isinstance(value, dict)
                }
            if isinstance(repos, list):
                for repo in repos:
                    if not isinstance(repo, str) or not repo:
                        continue
                    full_names.append(repo if "/" in repo else f"{owner}/{repo}")
        if detected_type == "organization":
            organization_context = bundle.context.get("organization", {})
            repos = organization_context.get("owned_repos", [])
            raw_repository_contexts = organization_context.get("repository_contexts")
            if isinstance(raw_repository_contexts, dict):
                repository_contexts_by_full_name = {
                    str(key): value
                    for key, value in raw_repository_contexts.items()
                    if isinstance(key, str) and isinstance(value, dict)
                }
            if isinstance(repos, list):
                for repo in repos:
                    if not isinstance(repo, str) or not repo:
                        continue
                    full_names.append(repo if "/" in repo else f"{owner}/{repo}")

        deduped_full_names = _deduplicate(full_names)

        # Default for user/organization flows: emit the owned repos as
        # `@id` references in `pulse:owns` (the rule-based person/org
        # agents already populate that field) without materialising
        # each repo as a full `schema:SoftwareSourceCode` entity. The
        # references survive in the graph; the heavyweight gimie work
        # is reserved for the repository flow where the user
        # explicitly asks about one repo. Set `V2_EXPAND_OWNED_REPOS=true`
        # to restore eager expansion.
        if (
            detected_type in {"user", "organization"}
            and not should_expand_owned_repos()
            and deduped_full_names
        ):
            warning_sink = runtime_context.setdefault("_fanout_warnings", [])
            if isinstance(warning_sink, list):
                _append_unique(
                    warning_sink,
                    (
                        f"repo_fanout: kept {len(deduped_full_names)} owned repos as "
                        f"`pulse:owns` references for {detected_type}={owner!r} without "
                        f"materialising full Repository entities (saves ~"
                        f"{len(deduped_full_names) * 10}s of gimie wall time). "
                        f"Set V2_EXPAND_OWNED_REPOS=true to restore eager expansion."
                    ),
                )
            return []

        cap = _resolve_repo_fanout_cap(detected_type)
        dropped_for_cap: list[str] = []
        if cap > 0 and len(deduped_full_names) > cap:
            dropped_for_cap = deduped_full_names[cap:]
            deduped_full_names = deduped_full_names[:cap]
            warning_sink = runtime_context.setdefault("_fanout_warnings", [])
            if isinstance(warning_sink, list):
                _append_unique(
                    warning_sink,
                    (
                        f"repo_fanout: capped at {cap} repos for {detected_type}={owner!r} "
                        f"(had {cap + len(dropped_for_cap)}); {len(dropped_for_cap)} additional "
                        f"repos skipped to keep the request within budget — "
                        f"set V2_MAX_REPO_FANOUT_{detected_type.upper()} higher (or to 0 to lift). "
                        f"Skipped: {', '.join(dropped_for_cap[:5])}"
                        f"{'…' if len(dropped_for_cap) > 5 else ''}"
                    ),
                )

        contexts: list[dict[str, Any]] = []
        for full_name in deduped_full_names:
            context: dict[str, Any] = {
                "full_name": full_name,
                "source_url": runtime_context.get("source_url"),
            }
            repository_context = repository_contexts_by_full_name.get(full_name)
            if isinstance(repository_context, dict) and repository_context:
                context["repository_context"] = deepcopy(repository_context)
            contexts.append(context)

        return contexts

    def _organization_fanout_contexts(  # noqa: C901, PLR0912
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        bundle = runtime_context.get("context_bundle")
        if not isinstance(bundle, ContextBundle):
            return []

        source_url = runtime_context.get("source_url")
        source_repositories = (
            self._repository_source_repositories(runtime_context)
            if detected_type == "repository"
            else []
        )
        repository_context_for_prompt: dict[str, Any] | None = None
        if detected_type == "repository":
            raw_repository_context = bundle.context.get("repository")
            if isinstance(raw_repository_context, dict) and raw_repository_context:
                repository_context_for_prompt = raw_repository_context
        contexts_by_org_name: dict[str, dict[str, Any]] = {}

        def _set_context(
            org_name: str,
            *,
            github_lookup_enabled: bool,
            include_source_repositories: bool = False,
            include_repository_context: bool = False,
        ) -> None:
            if not org_name:
                return
            existing_context = contexts_by_org_name.get(org_name)
            if existing_context is not None:
                existing_lookup = existing_context.get("github_lookup_enabled")
                if github_lookup_enabled and existing_lookup is False:
                    existing_context["github_lookup_enabled"] = True
                    if include_source_repositories and source_repositories:
                        existing_context["source_repositories"] = list(
                            source_repositories,
                        )
                    if (
                        include_repository_context
                        and repository_context_for_prompt is not None
                    ):
                        existing_context["repository_context"] = (
                            repository_context_for_prompt
                        )
                if (
                    include_source_repositories
                    and source_repositories
                    and "source_repositories" not in existing_context
                ):
                    existing_context["source_repositories"] = list(source_repositories)
                if (
                    include_repository_context
                    and repository_context_for_prompt is not None
                    and "repository_context" not in existing_context
                ):
                    existing_context["repository_context"] = repository_context_for_prompt
                return

            next_context: dict[str, Any] = {
                "org_name": org_name,
                "source_url": source_url,
                "github_lookup_enabled": github_lookup_enabled,
            }
            if include_source_repositories and source_repositories:
                next_context["source_repositories"] = list(source_repositories)
            if include_repository_context and repository_context_for_prompt is not None:
                next_context["repository_context"] = repository_context_for_prompt
            contexts_by_org_name[org_name] = next_context

        if detected_type == "repository":
            repository_context = bundle.context.get("repository", {})
            repository_metadata = repository_context.get("metadata", {})
            if isinstance(repository_metadata, dict):
                owner = repository_metadata.get("owner")
                if isinstance(owner, dict):
                    owner_login = owner.get("login")
                    owner_type = str(owner.get("type", "")).lower()
                    if isinstance(owner_login, str) and "organization" in owner_type:
                        _set_context(
                            owner_login,
                            github_lookup_enabled=True,
                            include_source_repositories=True,
                            include_repository_context=True,
                        )

        if detected_type == "user":
            user_context = bundle.context.get("user", {})
            profile = user_context.get("profile", {})
            if isinstance(profile, dict):
                company = profile.get("company")
                if isinstance(company, str) and company:
                    # One context per organization of a handle list
                    # ("@a, @b"), matching the person agent's affiliations.
                    for name in split_github_handle_list(company) or [company]:
                        _set_context(name, github_lookup_enabled=True)

        pipeline_outputs = runtime_context.get("pipeline_outputs", {})
        if isinstance(pipeline_outputs, dict):
            for result_key, payload in pipeline_outputs.items():
                if not str(result_key).startswith(STAGE_PERSON_AGENT):
                    continue
                memberships = payload.get("org:hasMembership") if isinstance(payload, dict) else None
                if not isinstance(memberships, list):
                    continue
                for membership in memberships:
                    if not isinstance(membership, str) or "_" not in membership:
                        continue
                    _, organization = membership.split("_", maxsplit=1)
                    if organization:
                        _set_context(
                            organization,
                            github_lookup_enabled=detected_type != "repository",
                            include_source_repositories=detected_type == "repository",
                            include_repository_context=detected_type == "repository",
                        )

        return self._mark_epfl_units(runtime_context, list(contexts_by_org_name.values()))

    def _mark_epfl_units(
        self, runtime_context: dict[str, Any], contexts: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Mark the organisations named by a person's Infoscience affiliation.

        That affiliation is an EPFL unit ("NLP"): the organisation agent must
        not look for it abroad.
        """
        epfl_units = {
            name
            for derivation in self._collect_stage_derivations(runtime_context, STAGE_PERSON_AGENT)
            for name in derivation.get("infoscience_affiliations") or []
            if isinstance(name, str)
        }
        for context in contexts:
            if context.get("org_name") in epfl_units:
                context["epfl_unit"] = True
        return contexts

    @staticmethod
    def _collect_stage_payloads(
        runtime_context: dict[str, Any],
        stage_prefix: str,
    ) -> list[dict[str, Any]]:
        pipeline_outputs = runtime_context.get("pipeline_outputs")
        if not isinstance(pipeline_outputs, dict):
            return []

        payloads: list[dict[str, Any]] = []
        for result_key in sorted(pipeline_outputs):
            if not str(result_key).startswith(stage_prefix):
                continue
            payload = pipeline_outputs[result_key]
            if isinstance(payload, dict) and payload:
                payloads.append(payload)
        return payloads

    @staticmethod
    def _collect_stage_derivations(
        runtime_context: dict[str, Any],
        stage_prefix: str,
    ) -> list[dict[str, Any]]:
        pipeline_agent_results = runtime_context.get("pipeline_agent_results")
        if not isinstance(pipeline_agent_results, dict):
            return []

        derivations: list[dict[str, Any]] = []
        for result_key in sorted(pipeline_agent_results):
            if not str(result_key).startswith(stage_prefix):
                continue
            result = pipeline_agent_results[result_key]
            if not isinstance(result, AgentResult):
                continue
            stats = result.stats
            if not isinstance(stats, dict):
                continue
            derivation = stats.get("derivation")
            if isinstance(derivation, dict):
                derivations.append(derivation)
        return derivations

    @staticmethod
    def _typed_entity_bucket_snapshot(
        runtime_context: dict[str, Any],
    ) -> dict[str, list[dict[str, Any]]]:
        buckets = TypedEntityBuckets()
        pipeline_outputs = runtime_context.get("pipeline_outputs")
        if not isinstance(pipeline_outputs, dict):
            return buckets.to_dict()

        for result_key in sorted(pipeline_outputs):
            payload = pipeline_outputs[result_key]
            if not isinstance(payload, dict) or not payload:
                continue
            bucket_name = infer_entity_bucket(agent_key=str(result_key), data=payload)
            if bucket_name is None:
                continue
            buckets.add(bucket_name, payload)

        return buckets.to_dict()

    def _class_agent_base_context(
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> dict[str, Any]:
        known_persons = self._collect_stage_payloads(runtime_context, STAGE_PERSON_AGENT)
        known_organizations = self._collect_stage_payloads(runtime_context, STAGE_ORG_AGENT)
        known_repositories = self._collect_stage_payloads(runtime_context, STAGE_REPO_AGENT)

        base_context: dict[str, Any] = {
            "detected_type": detected_type,
            "source_url": runtime_context.get("source_url"),
            "known_persons": deepcopy(known_persons),
            "known_organizations": deepcopy(known_organizations),
            "known_repositories": deepcopy(known_repositories),
            "person_derivations": self._collect_stage_derivations(
                runtime_context,
                STAGE_PERSON_AGENT,
            ),
            "organization_derivations": self._collect_stage_derivations(
                runtime_context,
                STAGE_ORG_AGENT,
            ),
            "repository_derivations": self._collect_stage_derivations(
                runtime_context,
                STAGE_REPO_AGENT,
            ),
            "typed_entity_buckets": self._typed_entity_bucket_snapshot(runtime_context),
        }

        if detected_type == "repository":
            full_name = self._repository_source_full_name(runtime_context)
            if isinstance(full_name, str) and full_name:
                base_context["full_name"] = full_name
            bundle = runtime_context.get("context_bundle")
            if isinstance(bundle, ContextBundle):
                repository_context = bundle.context.get("repository")
                if isinstance(repository_context, dict):
                    base_context["repository_context"] = deepcopy(repository_context)

        if detected_type == "user":
            base_context["username"] = self._require_url_info(runtime_context).owner

        if detected_type == "organization":
            base_context["org_name"] = self._require_url_info(runtime_context).owner

        return base_context

    @staticmethod
    def _person_derivations_by_id(
        runtime_context: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        derivations = PipelineOrchestrator._collect_stage_derivations(
            runtime_context,
            STAGE_PERSON_AGENT,
        )
        by_id: dict[str, dict[str, Any]] = {}
        for derivation in derivations:
            person_id = derivation.get("person_id")
            if isinstance(person_id, str) and person_id:
                by_id[person_id] = derivation
        return by_id

    @staticmethod
    def _repository_derivations_by_id(
        runtime_context: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        derivations = PipelineOrchestrator._collect_stage_derivations(
            runtime_context,
            STAGE_REPO_AGENT,
        )
        by_id: dict[str, dict[str, Any]] = {}
        for derivation in derivations:
            repository_id = derivation.get("repository_full_name")
            if isinstance(repository_id, str) and repository_id:
                by_id[repository_id] = derivation
        return by_id

    @staticmethod
    def _organization_derivations_by_id(
        runtime_context: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        derivations = PipelineOrchestrator._collect_stage_derivations(
            runtime_context,
            STAGE_ORG_AGENT,
        )
        by_id: dict[str, dict[str, Any]] = {}
        for derivation in derivations:
            organization_id = derivation.get("organization_id")
            if isinstance(organization_id, str) and organization_id:
                by_id[organization_id] = derivation
        return by_id

    @staticmethod
    def _merge_person_with_derivation(
        person: dict[str, Any],
        derivation: dict[str, Any] | None,
    ) -> dict[str, Any]:
        merged = deepcopy(person)
        if not isinstance(derivation, dict):
            return merged

        affiliation_names = derivation.get("affiliation_names")
        if isinstance(affiliation_names, list):
            merged["affiliations"] = [
                value
                for value in affiliation_names
                if isinstance(value, str) and value
            ]

        orcid_affiliations = derivation.get("orcid_affiliations")
        if isinstance(orcid_affiliations, list):
            merged["orcid_affiliations"] = [
                deepcopy(value)
                for value in orcid_affiliations
                if isinstance(value, dict)
            ]

        source_repositories = derivation.get("source_repositories")
        if isinstance(source_repositories, list):
            merged["source_repositories"] = [
                value
                for value in source_repositories
                if isinstance(value, str) and value
            ]

        return merged

    @staticmethod
    def _merge_repository_with_derivation(
        repository: dict[str, Any],
        derivation: dict[str, Any] | None,
    ) -> dict[str, Any]:
        merged = deepcopy(repository)
        if not isinstance(derivation, dict):
            return merged

        contributors = derivation.get("contributors")
        if isinstance(contributors, list):
            merged["contributors"] = [
                deepcopy(contributor)
                for contributor in contributors
                if isinstance(contributor, (dict, str))
            ]
        return merged

    @staticmethod
    def _merge_organization_with_derivation(
        organization: dict[str, Any],
        derivation: dict[str, Any] | None,
    ) -> dict[str, Any]:
        merged = deepcopy(organization)
        if not isinstance(derivation, dict):
            return merged

        owned_repositories = derivation.get("owned_repositories")
        if isinstance(owned_repositories, list):
            merged["pulse:owns"] = [
                value
                for value in owned_repositories
                if isinstance(value, str) and value
            ]

        parent_organization = derivation.get("parent_organization")
        if isinstance(parent_organization, str) and parent_organization:
            merged["org:unitOf"] = [parent_organization]
        elif isinstance(parent_organization, list):
            merged["org:unitOf"] = [
                value for value in parent_organization if isinstance(value, str) and value
            ]

        unit_ids = derivation.get("unit_ids")
        if isinstance(unit_ids, list):
            merged["org:hasUnit"] = [
                value
                for value in unit_ids
                if isinstance(value, str) and value
            ]

        return merged

    @staticmethod
    def _organization_lookup_tokens(organization: dict[str, Any]) -> list[str]:
        raw_tokens: list[str] = []
        for key in (
            "id",
            "schema:name",
            "schema:identifier",
            "pulse:githubOrganizationHandle",
        ):
            value = organization.get(key)
            if isinstance(value, str) and value:
                raw_tokens.append(value)

        identifiers = organization.get("identifiers")
        if isinstance(identifiers, dict):
            for key in (
                "pulse:ror",
                "pulse:infoscienceOrganizationIdentifier",
                "pulse:githubOrganizationHandle",
                "uuid",
            ):
                value = identifiers.get(key)
                if isinstance(value, str) and value:
                    raw_tokens.append(value)

        aliases = organization.get("aliases")
        if isinstance(aliases, list):
            raw_tokens.extend(alias for alias in aliases if isinstance(alias, str) and alias)

        acronyms = organization.get("acronyms")
        if isinstance(acronyms, list):
            raw_tokens.extend(acronym for acronym in acronyms if isinstance(acronym, str) and acronym)

        normalized_tokens: list[str] = []
        seen: set[str] = set()
        for token in raw_tokens:
            normalized = normalize_string(token)
            if not normalized or normalized in seen:
                continue
            normalized_tokens.append(normalized)
            seen.add(normalized)
        return normalized_tokens

    @staticmethod
    def _extract_person_org_references(person: dict[str, Any]) -> list[str]:
        references: list[str] = []

        affiliations = person.get("affiliations")
        if isinstance(affiliations, list):
            for affiliation in affiliations:
                if isinstance(affiliation, str) and affiliation:
                    references.append(affiliation)
                elif isinstance(affiliation, dict):
                    organization_id = affiliation.get("organizationId")
                    if isinstance(organization_id, str) and organization_id:
                        references.append(organization_id)
                    name = affiliation.get("name") or affiliation.get("schema:name")
                    if isinstance(name, str) and name:
                        references.append(name)

        memberships = person.get("org:hasMembership")
        if isinstance(memberships, list):
            for membership in memberships:
                if not isinstance(membership, str) or "_" not in membership:
                    continue
                _, organization_reference = membership.split("_", maxsplit=1)
                if organization_reference:
                    references.append(organization_reference)

        return references

    def _candidate_organizations_for_person(
        self,
        person: dict[str, Any],
        known_organizations: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        references = self._extract_person_org_references(person)
        if not references:
            return deepcopy(known_organizations)

        organizations_by_token: dict[str, dict[str, Any]] = {}
        for organization in known_organizations:
            for token in self._organization_lookup_tokens(organization):
                organizations_by_token.setdefault(token, organization)

        matched: list[dict[str, Any]] = []
        matched_ids: set[str] = set()
        for reference in references:
            normalized = normalize_string(reference)
            if not normalized:
                continue
            organization = organizations_by_token.get(normalized)
            if not isinstance(organization, dict):
                continue
            organization_id = organization.get("id")
            marker = organization_id if isinstance(organization_id, str) and organization_id else repr(organization)
            if marker in matched_ids:
                continue
            matched.append(deepcopy(organization))
            matched_ids.add(marker)

        if matched:
            return matched
        return deepcopy(known_organizations)

    def _article_fanout_contexts(  # noqa: C901
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        base_context = self._class_agent_base_context(runtime_context, detected_type)

        seeds: list[str] = []
        if detected_type == "repository":
            full_name = base_context.get("full_name")
            if isinstance(full_name, str) and full_name:
                seeds.append(full_name)
        if detected_type == "user":
            username = base_context.get("username")
            if isinstance(username, str) and username:
                seeds.append(username)
        if detected_type == "organization":
            org_name = base_context.get("org_name")
            if isinstance(org_name, str) and org_name:
                seeds.append(org_name)

        deduplicated_seeds = _deduplicate(seeds)
        contexts: list[dict[str, Any]] = []
        for seed in deduplicated_seeds:
            context = deepcopy(base_context)
            context["article_seed"] = seed
            if detected_type == "repository":
                context["full_name"] = seed
            if detected_type == "user":
                context["username"] = seed
            if detected_type == "organization":
                context["org_name"] = seed
            contexts.append(context)
        return contexts

    def _membership_fanout_contexts(
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        base_context = self._class_agent_base_context(runtime_context, detected_type)
        known_persons = base_context.get("known_persons")
        known_organizations = base_context.get("known_organizations")
        if not isinstance(known_persons, list) or not isinstance(known_organizations, list):
            return []
        if not known_persons or not known_organizations:
            return []

        person_derivations = self._person_derivations_by_id(runtime_context)
        organization_derivations = self._organization_derivations_by_id(runtime_context)
        merged_known_organizations: list[dict[str, Any]] = []
        for organization in sorted(
            [item for item in known_organizations if isinstance(item, dict)],
            key=lambda item: str(item.get("id", "")),
        ):
            organization_id = organization.get("id")
            merged_known_organizations.append(
                self._merge_organization_with_derivation(
                    organization,
                    organization_derivations.get(organization_id)
                    if isinstance(organization_id, str)
                    else None,
                ),
            )

        contexts: list[dict[str, Any]] = []
        seen_seeds: set[str] = set()

        for person in sorted(
            [item for item in known_persons if isinstance(item, dict)],
            key=lambda item: str(item.get("id", "")),
        ):
            person_id = person.get("id")
            if not isinstance(person_id, str) or not person_id or person_id in seen_seeds:
                continue
            seen_seeds.add(person_id)

            merged_person = self._merge_person_with_derivation(
                person,
                person_derivations.get(person_id),
            )
            context = deepcopy(base_context)
            context["membership_seed"] = person_id
            context["known_persons"] = [merged_person]
            context["known_organizations"] = deepcopy(merged_known_organizations)
            context["target_person"] = deepcopy(merged_person)
            context["target_organizations"] = self._candidate_organizations_for_person(
                merged_person,
                merged_known_organizations,
            )
            contexts.append(context)

        return contexts

    def _contribution_fanout_contexts(
        self,
        runtime_context: dict[str, Any],
        detected_type: str,
    ) -> list[dict[str, Any]]:
        """One context per `(person, repository)` pair.

        Each pair yields exactly one work item, because the data model says a
        person contributes to a repo exactly once. With multi-author repos
        this means N people × M repos = N×M agent calls; the agent verdict
        cache makes repeats cheap on re-runs.
        """
        base_context = self._class_agent_base_context(runtime_context, detected_type)
        known_persons = base_context.get("known_persons")
        known_repositories = base_context.get("known_repositories")
        if not isinstance(known_persons, list) or not isinstance(known_repositories, list):
            return []
        if not known_persons or not known_repositories:
            return []

        person_derivations = self._person_derivations_by_id(runtime_context)
        repository_derivations = self._repository_derivations_by_id(runtime_context)
        contexts: list[dict[str, Any]] = []
        seen_pairs: set[tuple[str, str]] = set()

        sorted_repositories = sorted(
            [item for item in known_repositories if isinstance(item, dict)],
            key=lambda item: str(
                item.get("id")
                or item.get("pulse:githubRepositoryHandle")
                or item.get("full_name")
                or "",
            ),
        )
        sorted_persons = sorted(
            [item for item in known_persons if isinstance(item, dict)],
            key=lambda item: str(item.get("id", "")),
        )

        for repository in sorted_repositories:
            repository_id = repository.get("id")
            if not isinstance(repository_id, str) or not repository_id:
                continue
            merged_repository = self._merge_repository_with_derivation(
                repository,
                repository_derivations.get(repository_id),
            )

            for person in sorted_persons:
                person_id = person.get("id")
                if not isinstance(person_id, str) or not person_id:
                    continue
                pair = (person_id, repository_id)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)

                merged_person = self._merge_person_with_derivation(
                    person,
                    person_derivations.get(person_id),
                )
                context = deepcopy(base_context)
                context["contribution_seed"] = repository_id
                context["known_persons"] = [merged_person]
                context["known_repositories"] = [merged_repository]
                context["target_person"] = merged_person
                context["target_repository"] = merged_repository
                contexts.append(context)

        return contexts
