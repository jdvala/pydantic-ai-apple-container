import contextlib
import json
import re
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import anyio
from anyio import CancelScope, open_process
from anyio.abc import ByteReceiveStream
from pydantic_ai import UserError
from pydantic_ai.workspaces import (
    CommandResult,
    SupportsCommands,
    WorkspaceBackend,
    WorkspaceCommand,
    WorkspaceError,
    WorkspaceOutputLimitError,
    WorkspaceRef,
    WorkspaceTimeoutError,
    WorkspaceUnavailableError,
)

PROVIDER = "apple-container"
WORKSPACE_LABEL_KEY = "ai.pydantic.workspace"
WORKSPACE_LABEL_VALUE = "true"
CONTAINER_ID_RE = re.compile(r"^pydantic-ai-[0-9a-f]{32}$")
DEFAULT_MAX_OUTPUT_BYTES = 10 * 1024 * 1024  # 10 MiB


_EXEC_WRAPPER = (
    'p="$1"; shift; echo $$ > "$p"; (exec "$@"); rc=$?; rm -f "$p"; exit "$rc"'
)

_KILL_WRAPPER = (
    'if [ -f "$1" ]; then '
    'pid=$(cat "$1" 2>/dev/null); '
    'rm -f "$1"; '
    'if [ -n "$pid" ] && [ -r "/proc/$pid/stat" ]; then '
    'stat=$(cat "/proc/$pid/stat" 2>/dev/null); '
    "rest=${stat##*) }; set -- $rest; pgid=$3; "
    'if [ -n "$pgid" ] && [ "$pgid" != "0" ] && [ "$pgid" != "1" ]; then '
    'kill -TERM -"$pgid" 2>/dev/null; sleep 0.1; kill -KILL -"$pgid" 2>/dev/null; '
    "else "
    'kill -TERM "$pid" 2>/dev/null; sleep 0.1; kill -KILL "$pid" 2>/dev/null; '
    "fi; "
    "fi; "
    "fi; "
    "exit 0"
)


def generate_container_id() -> str:
    return f"pydantic-ai-{uuid.uuid4().hex}"


def is_valid_container_id(container_id: str) -> bool:
    return bool(CONTAINER_ID_RE.match(container_id))


def _extract_working_dir(entry: dict[str, Any] | None) -> str:
    if entry is None:
        return "/"
    config = entry.get("configuration", {})
    init_process = config.get("initProcess", {})
    working_dir = init_process.get("workingDirectory")
    return working_dir if isinstance(working_dir, str) and working_dir else "/"


async def inspect_container(
    executable: str, container_id: str
) -> dict[str, Any] | None:
    exit_code, stdout, _ = await _run_cli([executable, "inspect", container_id])
    if exit_code != 0:
        return None

    # I think I should log what failed. Maybe later.
    try:
        data = json.loads(stdout.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None

    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0]
    return None


async def _run_cli(
    args: Sequence[str],
    *,
    timeout: float | None = None,
    max_output_bytes: int | None = None,
) -> tuple[int, bytes, bytes]:
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    total_bytes = 0
    output_exceeded = False
    exit_code = -1

    async with await open_process(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:

        async def _drain(
            stream: ByteReceiveStream | None,
            target: list[bytes],
            cancel_scope: CancelScope,
        ) -> None:
            nonlocal total_bytes, output_exceeded
            if stream is None:
                return
            async for chunk in stream:
                total_bytes += len(chunk)
                if max_output_bytes is not None and total_bytes > max_output_bytes:
                    output_exceeded = True
                    cancel_scope.cancel()
                    return
                target.append(chunk)

        # Read both out and err in task group to avoid deadlock within the alloted timeout.
        with anyio.move_on_after(timeout) as timeout_scope:
            async with anyio.create_task_group() as tg:
                tg.start_soon(_drain, process.stdout, stdout_chunks, tg.cancel_scope)
                tg.start_soon(_drain, process.stderr, stderr_chunks, tg.cancel_scope)

            if not output_exceeded:
                exit_code = await process.wait()

        if timeout_scope.cancelled_caught:
            with CancelScope(shield=True):
                process.kill()
                await process.wait()
            raise WorkspaceTimeoutError(
                f"Command timed out after {timeout}s",
                stdout=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
                stderr=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
            )

        if output_exceeded and max_output_bytes is not None:
            with anyio.CancelScope(shield=True):
                process.kill()
                await process.wait()
            raise WorkspaceOutputLimitError(
                f"Command output exceeded limit of {max_output_bytes} bytes",
                limit=max_output_bytes,
                stdout=b"".join(stdout_chunks).decode("utf-8", errors="replace"),
                stderr=b"".join(stderr_chunks).decode("utf-8", errors="replace"),
            )

    return exit_code, b"".join(stdout_chunks), b"".join(stderr_chunks)


class AppleContainerBackend(WorkspaceBackend, SupportsCommands):
    def __init__(
        self,
        image: str = "ubuntu:24.04",
        *,
        ref: WorkspaceRef | None = None,
        working_dir: str | None = None,
        allow_internet_access: bool = False,
        network: str | None = None,
        cpus: int | None = None,
        memory: str | None = None,
        executable: str = "container",
        max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    ) -> None:
        self._image = image
        self._ref = ref
        self._working_dir = working_dir
        self._allow_internet_access = allow_internet_access
        self._network = network
        self._cpus = cpus
        self._memory = memory
        self._executable = executable
        self._max_output_bytes = max_output_bytes
        self._connected = False
        self._lock = anyio.Lock()

        if not allow_internet_access and network is not None:
            raise UserError(
                "Cannot specify `network` when `allow_internet_access=False`."
            )

    @property
    def ref(self) -> WorkspaceRef | None:
        return self._ref

    async def _inspect(self, container_id: str) -> dict[str, Any] | None:
        return await inspect_container(self._executable, container_id)

    async def _connect(self) -> str:
        async with self._lock:
            if self._connected:
                assert self._ref is not None
                return self._ref.id

            if self._ref is None:
                container_id = generate_container_id()
                cmd = [
                    self._executable,
                    "run",
                    "-d",
                    "--init",
                    "--name",
                    container_id,
                    "--label",
                    f"{WORKSPACE_LABEL_KEY}={WORKSPACE_LABEL_VALUE}",
                ]
                if not self._allow_internet_access:
                    cmd.extend(["--network", "none"])
                elif self._network is not None:
                    cmd.extend(["--network", self._network])

                if self._working_dir is not None:
                    cmd.extend(["--workdir", self._working_dir])
                if self._cpus is not None:
                    cmd.extend(["--cpus", str(self._cpus)])
                if self._memory is not None:
                    cmd.extend(["--memory", self._memory])

                cmd.extend(
                    [
                        "--entrypoint",
                        "/bin/sh",
                        self._image,
                        "-c",
                        "while true; do sleep 86400; done",
                    ]
                )

                with anyio.CancelScope(shield=True):
                    exit_code, _, stderr = await _run_cli(cmd)
                    if exit_code != 0:
                        err = stderr.decode("utf-8", errors="replace").strip()
                        raise WorkspaceError(f"Failed to start container: {err}")
                    self._ref = WorkspaceRef(provider=PROVIDER, id=container_id)

                if self._working_dir is None:
                    entry = await self._inspect(container_id)
                    self._working_dir = _extract_working_dir(entry)
            else:
                container_id = self._ref.id
                if not is_valid_container_id(container_id):
                    raise WorkspaceUnavailableError(
                        f"Invalid container ID: {container_id!r}"
                    )

                entry = await self._inspect(container_id)
                if entry is None:
                    raise WorkspaceUnavailableError(
                        f"Container {container_id!r} does not exist"
                    )

                status = entry.get("status")
                state = status.get("state") if isinstance(status, dict) else status
                if state != "running":
                    raise WorkspaceUnavailableError(
                        f"Container {container_id!r} is not running"
                    )

                labels = entry.get("configuration", {}).get("labels", {})
                if labels.get(WORKSPACE_LABEL_KEY) != WORKSPACE_LABEL_VALUE:
                    raise WorkspaceUnavailableError(
                        f"Container {container_id!r} is not managed by {PROVIDER}"
                    )

                if self._working_dir is None:
                    self._working_dir = _extract_working_dir(entry)

            self._connected = True
            return container_id

    async def working_dir(self) -> str:
        await self._connect()
        assert self._working_dir is not None
        return self._working_dir

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        container_id = await self._connect()
        cmd = [self._executable, "exec"]
        if self._working_dir is not None:
            cmd.extend(["--workdir", self._working_dir])
        if env:
            cmd.extend(item for k, v in env.items() for item in ("-e", f"{k}={v}"))

        if shell:
            if not isinstance(command, str):
                raise TypeError("command must be a str when shell=True")
            inner_args = ["/bin/sh", "-c", command]
        else:
            if isinstance(command, str):
                raise TypeError("command must be a sequence of str when shell=False")
            inner_args = list(command)
            if not inner_args:
                raise ValueError("command must not be empty")

        pid_file = f"/tmp/.pydantic-ai-exec-{uuid.uuid4().hex}.pid"
        exec_args = [
            "/bin/sh",
            "-c",
            _EXEC_WRAPPER,
            "_",
            pid_file,
            *inner_args,
        ]

        # add container id
        cmd.extend(["--", container_id])
        cmd.extend(exec_args)

        try:
            exit_code, stdout, stderr = await _run_cli(
                cmd, timeout=timeout, max_output_bytes=self._max_output_bytes
            )
            if exit_code != 0:
                entry = await self._inspect(container_id)
                status = entry.get("status") if entry is not None else None
                state = status.get("state") if isinstance(status, dict) else status
                if entry is None or state != "running":
                    self._connected = False
                    raise WorkspaceUnavailableError(
                        f"Container {container_id!r} is no longer running"
                    )
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self._kill_exec(container_id, pid_file)
            raise

        return CommandResult(
            exit_code=exit_code,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
        )

    async def _kill_exec(self, container_id: str, pid_file: str) -> None:
        cmd = [
            self._executable,
            "exec",
            "--",
            container_id,
            "/bin/sh",
            "-c",
            _KILL_WRAPPER,
            "_",
            pid_file,
        ]
        with contextlib.suppress(OSError, TimeoutError, WorkspaceError):
            await _run_cli(cmd, timeout=5.0)
