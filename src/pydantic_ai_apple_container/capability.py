from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import Authority
from pydantic_ai.workspaces import (
    AuthorityWorkspace,
    ReadOnlyWorkspace,
    Workspace,
    WorkspaceBackend,
    WorkspaceError,
    WorkspaceRef,
)

from .backend import (
    DEFAULT_MAX_OUTPUT_BYTES,
    PROVIDER,
    WORKSPACE_LABEL_KEY,
    WORKSPACE_LABEL_VALUE,
    AppleContainerBackend,
    _run_cli,
    inspect_container,
    is_valid_container_id,
)


@dataclass
class AppleContainer(AbstractCapability[Any]):
    """Run agent commands and file operations in an Apple `container` micro-VM."""

    image: str | None = "ubuntu:24.04"
    working_dir: str | None = None
    allow_internet_access: bool = False
    network: str | None = None
    cpus: int | None = None
    memory: str | None = None
    executable: str = "container"
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    read_only: bool = False
    authority: Authority = "operator"
    path_authority: Mapping[str, Authority] | None = None

    def __post_init__(self) -> None:
        if not self.allow_internet_access and self.network is not None:
            raise UserError(
                "Cannot specify `network` when `allow_internet_access=False`."
            )

    def get_workspace(
        self,
        ctx: RunContext[Any],
        *,
        ref: WorkspaceRef | None,
    ) -> WorkspaceBackend | Workspace | None:
        if ref is not None:
            if ref.provider != PROVIDER:
                return None
            backend = AppleContainerBackend(
                image=self.image or "",
                ref=ref,
                working_dir=self.working_dir,
                allow_internet_access=self.allow_internet_access,
                network=self.network,
                cpus=self.cpus,
                memory=self.memory,
                executable=self.executable,
                max_output_bytes=self.max_output_bytes,
            )
        else:
            if self.image is None:
                return None
            backend = AppleContainerBackend(
                image=self.image,
                working_dir=self.working_dir,
                allow_internet_access=self.allow_internet_access,
                network=self.network,
                cpus=self.cpus,
                memory=self.memory,
                executable=self.executable,
                max_output_bytes=self.max_output_bytes,
            )

        workspace: WorkspaceBackend | Workspace = backend
        if self.authority != "operator" or self.path_authority:
            workspace = AuthorityWorkspace(
                Workspace(backend),
                authority=self.authority,
                path_authority=self.path_authority,
            )
        if self.read_only:
            workspace = ReadOnlyWorkspace(
                workspace if isinstance(workspace, Workspace) else Workspace(workspace)
            )
        return workspace

    async def destroy(self, ref: WorkspaceRef) -> None:
        """Stop and remove a container created by this capability (idempotent)."""
        if ref.provider != PROVIDER:
            raise UserError(f"Cannot destroy workspace from provider {ref.provider!r}")
        if not is_valid_container_id(ref.id):
            raise UserError(f"Invalid container ID: {ref.id!r}")

        entry = await inspect_container(self.executable, ref.id)
        if entry is None:
            return

        labels = entry.get("configuration", {}).get("labels", {})
        if labels.get(WORKSPACE_LABEL_KEY) != WORKSPACE_LABEL_VALUE:
            raise UserError(
                f"Refusing to delete container {ref.id!r}: missing {WORKSPACE_LABEL_KEY} label"
            )

        exit_code, _, stderr = await _run_cli(
            [self.executable, "delete", "--force", "--", ref.id]
        )
        if exit_code != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            raise WorkspaceError(f"Failed to delete container {ref.id!r}: {err}")
