from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import pytest
from pydantic_ai.workspaces import WorkspaceBackend, WorkspaceRef
from pydantic_ai.workspaces.conformance import WorkspaceBackendSuite

from pydantic_ai_apple_container import AppleContainer, AppleContainerBackend

TEST_IMAGE = "ubuntu:24.04"


@pytest.mark.integration
class TestAppleContainerConformance(WorkspaceBackendSuite):
    @pytest.fixture(scope="class")
    @classmethod
    def anyio_backend(cls) -> str:
        return "asyncio"

    @pytest.fixture(scope="class")
    @classmethod
    async def backend(cls) -> AsyncIterator[AppleContainerBackend]:
        b = AppleContainerBackend(image=TEST_IMAGE)
        yield b
        if b.ref is not None:
            await AppleContainer(image=TEST_IMAGE).destroy(b.ref)

    @pytest.fixture
    async def fresh_backend(self) -> AsyncIterator[Callable[[], AppleContainerBackend]]:
        created: list[AppleContainerBackend] = []

        def _make() -> AppleContainerBackend:
            b = AppleContainerBackend(image=TEST_IMAGE)
            created.append(b)
            return b

        yield _make

        cap = AppleContainer(image=TEST_IMAGE)
        for b in created:
            if b.ref is not None:
                await cap.destroy(b.ref)

    @pytest.fixture
    def attach_backend(self) -> Callable[[WorkspaceRef], WorkspaceBackend]:
        def _attach(ref: WorkspaceRef) -> WorkspaceBackend:
            return AppleContainerBackend(image=TEST_IMAGE, ref=ref)

        return _attach

    @pytest.fixture
    async def destructive_backend(
        self,
    ) -> AsyncIterator[Callable[[], AppleContainerBackend]]:
        created: list[AppleContainerBackend] = []

        def _make() -> AppleContainerBackend:
            b = AppleContainerBackend(image=TEST_IMAGE)
            created.append(b)
            return b

        yield _make

        cap = AppleContainer(image=TEST_IMAGE)
        for b in created:
            if b.ref is not None:
                await cap.destroy(b.ref)

    @pytest.fixture
    def destroy_environment(
        self,
    ) -> Callable[[WorkspaceBackend], Coroutine[Any, Any, None]]:
        cap = AppleContainer(image=TEST_IMAGE)

        async def _destroy(backend: WorkspaceBackend) -> None:
            if backend.ref is not None:
                await cap.destroy(backend.ref)

        return _destroy
