"""No agent or pipeline stage may call a synchronous provider on the loop.

Provider methods do blocking HTTP. Called on the event-loop thread they stall
the loop that serves every concurrent extraction and every job poll — see
AGENTS.md ("Async agents must offload synchronous provider I/O with
``asyncio.to_thread``"). This is a structural check over the source, so new
code that forgets the rule fails here without anyone writing a test for it.

Three ways onto the loop are checked:

- a provider method called inside an ``async def``;
- a module-level sync helper that calls a provider method, called from an
  ``async def`` in the same module;
- a sync function registered as a pipeline ``Stage`` that is handed
  ``state.providers``: ``run_pipeline`` calls sync stages on the loop.

A call counts as offloaded when it is awaited (an async provider such as the
RAG adapters) or appears inside an ``asyncio.to_thread`` /
``run_in_executor`` call. Calls inside a nested ``def`` or ``lambda`` are
skipped: where those run depends on their caller.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import git_metadata_extractor

PACKAGE_DIR = Path(git_metadata_extractor.__file__).parent
SCANNED_DIRS = (PACKAGE_DIR / "agents", PACKAGE_DIR / "pipeline")
_OFFLOADERS = {"to_thread", "run_in_executor"}
_PROVIDER_NAME = re.compile(r"(^|_)provider$")


def _is_provider_receiver(node: ast.expr) -> bool:
    """`providers.<x>`, `self.providers.<x>`, or a name like `orcid_provider`."""
    if isinstance(node, ast.Name):
        return bool(_PROVIDER_NAME.search(node.id))
    if isinstance(node, ast.Attribute):
        owner = node.value
        if isinstance(owner, ast.Name) and owner.id == "providers":
            return True
        if isinstance(owner, ast.Attribute) and owner.attr == "providers":
            return True
    return False


def _is_provider_call(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and _is_provider_receiver(node.func.value)
    )


def _runs_off_the_loop(
    call: ast.Call,
    function: ast.AsyncFunctionDef,
    parents: dict,
) -> bool:
    """Awaited, inside a to_thread/run_in_executor call, or in a nested scope."""
    if isinstance(parents.get(call), ast.Await):
        return True
    node = parents[call]
    while node is not function:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            return True  # nested scope: runs wherever its caller runs it
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in _OFFLOADERS:
            return True
        node = parents[node]
    return False


def _sync_io_helpers(tree: ast.Module) -> set[str]:
    """Module-level sync functions that call a provider method themselves."""
    return {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and any(_is_provider_call(call) for call in ast.walk(node))
    }


def _blocking_provider_calls(tree: ast.Module) -> list[tuple[int, str, str]]:
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    helpers = _sync_io_helpers(tree)

    def blocks(call: ast.AST) -> bool:
        if _is_provider_call(call):
            return True
        return (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id in helpers
        )

    return [
        (call.lineno, function.name, ast.unparse(call.func))
        for function in ast.walk(tree)
        if isinstance(function, ast.AsyncFunctionDef)
        for call in ast.walk(function)
        if blocks(call) and not _runs_off_the_loop(call, function, parents)
    ]


def _uses_state_providers(function: ast.FunctionDef) -> bool:
    return any(
        isinstance(node, ast.Attribute)
        and node.attr == "providers"
        and isinstance(node.value, ast.Name)
        and node.value.id == "state"
        for node in ast.walk(function)
    )


def _sync_stages_given_providers(tree: ast.Module) -> list[tuple[int, str, str]]:
    """`Stage(run=f)` where `f` is a sync function that reads `state.providers`."""
    sync_functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    found = []
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and getattr(call.func, "id", "") == "Stage"):
            continue
        run = next((kw.value for kw in call.keywords if kw.arg == "run"), None)
        function = sync_functions.get(getattr(run, "id", ""))
        if function is not None and _uses_state_providers(function):
            found.append((function.lineno, function.name, "state.providers"))
    return found


def test_agents_and_stages_offload_synchronous_provider_io():
    offenders = [
        f"{path.relative_to(PACKAGE_DIR.parent)}:{line} {function}() calls {target}"
        for directory in SCANNED_DIRS
        for path in sorted(directory.rglob("*.py"))
        for tree in [ast.parse(path.read_text(encoding="utf-8"))]
        for line, function, target in (
            _blocking_provider_calls(tree) + _sync_stages_given_providers(tree)
        )
    ]
    assert not offenders, (
        "provider I/O on the event loop; wrap it in `await asyncio.to_thread(...)`:\n  "
        + "\n  ".join(offenders)
    )


def test_guard_detects_a_direct_call_and_accepts_offloaded_ones():
    source = """
async def run(providers, orcid_provider, rag_provider):
    providers.github.get_user("a")
    await asyncio.to_thread(providers.github.get_user, "b")
    await rag_provider.search("c")
    orcid_provider.search_persons("d")
    unavailable_providers.append("e")

    def later():
        providers.github.get_user("f")
    await asyncio.to_thread(later)
"""
    assert [target for _, _, target in _blocking_provider_calls(ast.parse(source))] == [
        "providers.github.get_user",
        "orcid_provider.search_persons",
    ]


def test_guard_follows_a_sync_helper_one_level():
    source = """
def lookup(github_provider, handle):
    return github_provider.get_user(handle)

def pure(value):
    return value

async def stage(github_provider):
    lookup(github_provider, "a")
    await asyncio.to_thread(lookup, github_provider, "b")
    pure("c")
"""
    assert _blocking_provider_calls(ast.parse(source)) == [(9, "stage", "lookup")]


def test_guard_rejects_a_sync_stage_handed_the_providers():
    source = """
def _blocking(state):
    state.reconciled = check(state.reconciled, state.providers)

async def _offloaded(state):
    state.reconciled = await asyncio.to_thread(check, state.reconciled, state.providers)

def _pure(state):
    state.reconciled = tidy(state.reconciled)

CHAIN = [
    Stage(name="blocking", run=_blocking),
    Stage(name="offloaded", run=_offloaded),
    Stage(name="pure", run=_pure),
]
"""
    assert _sync_stages_given_providers(ast.parse(source)) == [
        (2, "_blocking", "state.providers"),
    ]
