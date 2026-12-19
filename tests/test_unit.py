from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic_ai.exceptions import UserError
from pydantic_ai.workspaces import (
    WorkspaceError,
    WorkspaceRef,
    WorkspaceUnavailableError,
)

import pydantic_ai_apple_container.backend as backend_mod
import pydantic_ai_apple_container.capability as capability_mod
from pydantic_ai_apple_container import AppleContainer, AppleContainerBackend


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _mock_cli(
    monkeypatch: pytest.MonkeyPatch,
    handler: Any,
) -> None:
    """Patch _run_cli in both backend and capability modules."""
    monkeypatch.setattr(backend_mod, "_run_cli", handler, raising=False)
    monkeypatch.setattr(capability_mod, "_run_cli", handler, raising=False)


@pytest.fixture(autouse=True)
def _forbid_real_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent any unit test from accidentally invoking the real container CLI."""

    async def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Unit tests must not invoke the real container CLI")

    _mock_cli(monkeypatch, fail)


@pytest.mark.anyio
async def test_run_rejects_str_when_shell_false() -> None:
    backend = AppleContainerBackend(image="ubuntu:24.04")
    with pytest.raises(TypeError):
        await backend.run("echo hi", shell=False)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_run_rejects_list_when_shell_true() -> None:
    backend = AppleContainerBackend(image="ubuntu:24.04")
    with pytest.raises(TypeError):
        await backend.run(["echo", "hi"], shell=True)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_run_rejects_empty_command() -> None:
    backend = AppleContainerBackend(image="ubuntu:24.04")
    with pytest.raises(ValueError):
        await backend.run([], shell=False)


@pytest.mark.anyio
async def test_connect_raises_workspace_error_on_start_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_cli(cmd: list[str], **_kwargs: Any) -> tuple[int, bytes, bytes]:
        return 1, b"", b"daemon not running"

    _mock_cli(monkeypatch, fake_cli)

    backend = AppleContainerBackend(image="ubuntu:24.04")
    with pytest.raises(WorkspaceError, match="Failed to start container"):
        await backend.run(["true"], shell=False)


@pytest.mark.anyio
async def test_reattach_rejects_invalid_container_id() -> None:
    ref = WorkspaceRef(provider="apple-container", id="not-a-valid-id")
    backend = AppleContainerBackend(image="ubuntu:24.04", ref=ref)
    with pytest.raises(WorkspaceUnavailableError, match="Invalid container ID"):
        await backend.run(["true"], shell=False)


@pytest.mark.anyio
async def test_reattach_rejects_stopped_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = "pydantic-ai-" + "a" * 32
    inspect_payload = [
        {
            "id": cid,
            "status": {"state": "stopped"},
            "configuration": {
                "labels": {"ai.pydantic.workspace": "true"},
                "initProcess": {"workingDirectory": "/"},
            },
        }
    ]

    async def fake_cli(cmd: list[str], **_kwargs: Any) -> tuple[int, bytes, bytes]:
        return 0, json.dumps(inspect_payload).encode(), b""

    _mock_cli(monkeypatch, fake_cli)

    ref = WorkspaceRef(provider="apple-container", id=cid)
    backend = AppleContainerBackend(image="ubuntu:24.04", ref=ref)
    with pytest.raises(WorkspaceUnavailableError, match="not running"):
        await backend.run(["true"], shell=False)


@pytest.mark.anyio
async def test_reattach_rejects_unlabeled_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = "pydantic-ai-" + "b" * 32
    inspect_payload = [
        {
            "id": cid,
            "status": {"state": "running"},
            "configuration": {
                "labels": {},
                "initProcess": {"workingDirectory": "/"},
            },
        }
    ]

    async def fake_cli(cmd: list[str], **_kwargs: Any) -> tuple[int, bytes, bytes]:
        return 0, json.dumps(inspect_payload).encode(), b""

    _mock_cli(monkeypatch, fake_cli)

    ref = WorkspaceRef(provider="apple-container", id=cid)
    backend = AppleContainerBackend(image="ubuntu:24.04", ref=ref)
    with pytest.raises(WorkspaceUnavailableError, match="not managed"):
        await backend.run(["true"], shell=False)


@pytest.mark.anyio
async def test_destroy_rejects_wrong_provider() -> None:
    cap = AppleContainer(image="ubuntu:24.04")
    ref = WorkspaceRef(provider="docker", id="pydantic-ai-" + "c" * 32)
    with pytest.raises(UserError):
        await cap.destroy(ref)


@pytest.mark.anyio
async def test_destroy_refuses_unlabeled_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = "pydantic-ai-" + "d" * 32
    inspect_payload = [
        {
            "id": cid,
            "status": {"state": "running"},
            "configuration": {"labels": {}},
        }
    ]

    async def fake_cli(cmd: list[str], **_kwargs: Any) -> tuple[int, bytes, bytes]:
        return 0, json.dumps(inspect_payload).encode(), b""

    _mock_cli(monkeypatch, fake_cli)

    cap = AppleContainer(image="ubuntu:24.04")
    ref = WorkspaceRef(provider="apple-container", id=cid)
    with pytest.raises(UserError, match="missing ai.pydantic.workspace label"):
        await cap.destroy(ref)
