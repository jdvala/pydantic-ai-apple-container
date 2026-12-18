
```markdown
# pydantic-ai-apple-container

A [Pydantic AI](https://ai.pydantic.dev/) workspace backend powered by Apple's native [`container`](https://github.com/apple/container) CLI, running isolated Linux micro-VMs on Apple Silicon.

Passes the full `pydantic_ai.workspaces.conformance.WorkspaceBackendSuite` (48/48 tests).

## Features

- **Hardware-isolated micro-VMs:** Each workspace runs in its own lightweight Linux VM via Apple's `container` runtime rather than a shared kernel.
- **Full `WorkspaceBackend` conformance:** Supports `shell=True` and `shell=False` execution, POSIX exit codes (`126`/`127`), `stdin` at EOF, environment variables, timeouts, and output limits.
- **Process-group cancellation:** Cancelling or timing out a command terminates the foreground process group inside the micro-VM without disturbing detached background processes.
- **Safe lifecycle management:** Containers are tagged with `ai.pydantic.workspace=true` and validated against a strict ID pattern (`pydantic-ai-<32-hex>`). Both reattach and `destroy()` refuse to operate on unlabeled or unmanaged containers.
- **Network & resource controls:** Configure CPU count, memory limit, working directory, and internet/network access per workspace.

## Requirements

- **macOS 26+** on **Apple Silicon**
- Apple's [`container`](https://github.com/apple/container) CLI installed with the system service running:
  ```bash
  container system start

```

* **Python 3.12+**

## Installation

```bash
uv add pydantic-ai-apple-container

```

Or with `pip`:

```bash
pip install pydantic-ai-apple-container

```

## Quick Start

### Using `AppleContainer` with a Pydantic AI Agent

```python
from pydantic_ai import Agent
from pydantic_ai_apple_container import AppleContainer

agent = Agent(
    'openai:gpt-5',
    capabilities=[
        AppleContainer(
            image='ubuntu:24.04',
            cpus=2,
            memory='1G',
            allow_internet_access=False,
        )
    ],
)

result = agent.run_sync('Write a Python script that prints the first 10 primes and run it.')
print(result.output)

```

### Using `AppleContainerBackend` Directly

```python
import anyio
from pydantic_ai_apple_container import AppleContainer, AppleContainerBackend


async def main() -> None:
    capability = AppleContainer(image='ubuntu:24.04')
    backend = AppleContainerBackend(image='ubuntu:24.04')

    try:
        res = await backend.run(['uname', '-a'], shell=False)
        print(res.stdout)

        # Reattach to an existing running container using its WorkspaceRef
        assert backend.ref is not None
        reattached = AppleContainerBackend(image='ubuntu:24.04', ref=backend.ref)
        res2 = await reattached.run('echo "hello from micro-VM"', shell=True)
        print(res2.stdout)
    finally:
        if backend.ref is not None:
            await capability.destroy(backend.ref)


anyio.run(main)

```

## Configuration

| Parameter | Default | Description |
| --- | --- | --- |
| `image` | *(required)* | OCI container image reference (e.g. `ubuntu:24.04`, `python:3.13-slim`). |
| `working_dir` | `None` | Initial working directory inside the container. Defaults to the image's configured `WORKDIR`. |
| `cpus` | `None` | Number of vCPUs allocated to the micro-VM (`--cpus`). |
| `memory` | `None` | Memory limit passed to the runtime (e.g. `'1G'`, `'512M'`). |
| `allow_internet_access` | `False` | When `False`, attaches `--network none` to isolate the VM from external networks. |
| `network` | `None` | Custom container network name (used when `allow_internet_access=True`). |
| `max_output_bytes` | `10 MiB` | Maximum captured stdout/stderr size per command. |
| `executable` | `'container'` | Path or name of the Apple `container` CLI binary. |

## Development

Install dependencies with `uv`:

```bash
uv sync --dev

```

### Running Tests

Tests are split into fast mocked unit tests (run in GitHub Actions) and live micro-VM conformance tests (run locally on Apple Silicon):

```bash
# Unit tests (no container daemon required)
uv run pytest -m "not integration" -v

# Full WorkspaceBackendSuite conformance tests (requires macOS 26+ & `container system start`)
uv run pytest -m integration -v -rs

```

### Linting, Formatting, and Type Checking

```bash
uv run ruff check .
uv run ruff format --check .
uv run ty check

```

## License

MIT

