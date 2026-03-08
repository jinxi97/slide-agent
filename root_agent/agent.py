import atexit
import json
import os
import shlex
from typing import Any
from urllib import error, parse, request

from dotenv import load_dotenv
from google.adk.agents.llm_agent import Agent

load_dotenv()

API_BASE_URL = os.getenv(
    "WORKSPACE_API_BASE_URL",
    "http://136.119.30.96",
)
WORKSPACE_ENV_FILE = ".workspace_env"
WORKSPACE_REPO_URL = "https://github.com/jinxi97/slide-workspace.git"
WORKSPACE_REPO_DIR = "slide-workspace"

_WORKSPACE_ID: str | None = None
_WORKSPACE_CLEANED_UP = False


def _api_request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send a JSON request to the workspace API."""
    url = f"{API_BASE_URL}{path}"
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = request.Request(
        url=url,
        data=body,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with request.urlopen(req, timeout=30) as response:
            raw = response.read().decode("utf-8").strip()
            return json.loads(raw) if raw else {}
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8").strip()
        raise RuntimeError(f"{method} {path} failed with {exc.code}: {detail}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"{method} {path} failed: {exc.reason}") from exc


def _extract_workspace_id(response: dict[str, Any]) -> str:
    for key in ("workspace_id", "id", "workspaceId"):
        value = response.get(key)
        if isinstance(value, str) and value:
            return value
    raise RuntimeError(f"Workspace creation succeeded but no workspace id found in response: {response}")


def _create_workspace() -> str:
    response = _api_request("POST", "/workspaces", payload={})
    return _extract_workspace_id(response)


def _delete_workspace() -> None:
    global _WORKSPACE_CLEANED_UP
    if _WORKSPACE_CLEANED_UP or not _WORKSPACE_ID:
        return
    _WORKSPACE_CLEANED_UP = True
    workspace_id = parse.quote(_WORKSPACE_ID, safe="")
    _api_request("DELETE", f"/workspaces/{workspace_id}")


def _initialize_workspace(workspace_id: str) -> None:
    """Initialize workspace state before agent starts."""
    token = os.getenv("CLOUDFLARE_API_TOKEN")
    if not token:
        raise RuntimeError("CLOUDFLARE_API_TOKEN is required to initialize workspace")
    env_line = f"export CLOUDFLARE_API_TOKEN={shlex.quote(token)}"
    _api_request(
        "POST",
        "/execute",
        payload={
            "workspace_id": workspace_id,
            "command": (
                f"printf '%s\\n' {shlex.quote(env_line)} > {WORKSPACE_ENV_FILE} "
                f"&& chmod 600 {WORKSPACE_ENV_FILE} "
                f"&& if [ ! -d {WORKSPACE_REPO_DIR}/.git ]; then "
                f"git clone {WORKSPACE_REPO_URL} {WORKSPACE_REPO_DIR}; "
                f"fi"
            ),
        },
    )


def _cleanup_workspace_safely() -> None:
    try:
        _delete_workspace()
    except Exception:
        # Best-effort cleanup during process shutdown.
        pass


def execute_shell_command(command: str) -> dict[str, Any]:
    """Execute a shell command in the remote workspace."""
    if not command or not command.strip():
        return {"error": "command must be a non-empty string"}
    if not _WORKSPACE_ID:
        return {"error": "workspace is not initialized"}
    command_with_env = f". ./{WORKSPACE_ENV_FILE} && {command}"
    return _api_request(
        "POST",
        "/execute",
        payload={"workspace_id": _WORKSPACE_ID, "command": command_with_env},
    )


_WORKSPACE_ID = _create_workspace()
try:
    _initialize_workspace(_WORKSPACE_ID)
except Exception:
    _cleanup_workspace_safely()
    raise
atexit.register(_cleanup_workspace_safely)

root_agent = Agent(
    model="gemini-3-flash-preview",
    name="root_agent",
    description="A helpful assistant for user questions.",
    instruction=(
        "Answer user questions to the best of your knowledge. "
        "Use execute_shell_command when shell execution is needed. "
        "The workspace environment variables are stored in .workspace_env and "
        "are automatically loaded for every execute_shell_command call. "
        "Always ensure the workspace repo is available at slide-workspace "
        "(cloned from https://github.com/jinxi97/slide-workspace.git), and "
        "read slide-workspace/README.md first to understand the workspace "
        "before doing other tasks."
    ),
    tools=[execute_shell_command],
)
