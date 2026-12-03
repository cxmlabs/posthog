"""Kubernetes-backed sandbox provider.

One Pod per sandbox in ``SANDBOX_K8S_NAMESPACE``, isolated by a RuntimeClass (gVisor on GKE
Sandbox). The Pod runs the published Modal base image, so the shared
``AgentServerLaunchMixin`` drives it unchanged through ``execute``. The worker reaches the
agent-server directly on the Pod IP, which the cluster NetworkPolicy restricts to the
PostHog worker and web Pods.

Resume snapshots and preview tunnels are not supported: every run cold-boots from the image.
"""

from __future__ import annotations

import re
import time
import uuid
import shlex
import logging
import ipaddress
from collections.abc import Iterable
from functools import lru_cache
from typing import Any, Literal
from urllib.parse import urlparse

from django.conf import settings

from kubernetes import (
    client as k8s,
    config as k8s_config,
)
from kubernetes.client.rest import ApiException
from kubernetes.stream import stream as k8s_stream
from kubernetes.stream.ws_client import WSClient

from products.tasks.backend.exceptions import (
    SandboxCleanupError,
    SandboxExecutionError,
    SandboxNotFoundError,
    SandboxNotRunningError,
    SandboxProvisionError,
    SandboxTimeoutError,
    SnapshotCreationError,
)
from products.tasks.backend.logic.services.agent_server_launcher import AGENT_SERVER_PORT, AgentServerLaunchMixin

from .sandbox import (
    WORKING_DIR,
    AgentServerResult,
    ExecutionResult,
    ExecutionStream,
    SandboxConfig,
    SandboxStatus,
    SandboxTemplate,
    redact_sandbox_command,
    sandbox_repo_path,
)

logger = logging.getLogger(__name__)

SANDBOX_POD_LABEL = "posthog.com/tasks-sandbox"
# The sandbox NetworkPolicy denies all egress to Pods with this label set to "blocked".
SANDBOX_NETWORK_LABEL = "posthog.com/sandbox-network"
_NAME_ANNOTATION = "posthog.com/sandbox-name"
_CONTAINER_NAME = "sandbox"

_POD_NAME_INVALID_CHARS = re.compile(r"[^a-z0-9-]+")
_ANNOTATION_NAME = re.compile(r"[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?")
# These waiting reasons do not recover without a change to the Pod spec or the image.
_FATAL_WAITING_REASONS = frozenset(
    {
        "ErrImagePull",
        "ImagePullBackOff",
        "InvalidImageName",
        "CreateContainerConfigError",
        "CreateContainerError",
        "CrashLoopBackOff",
    }
)
_EXEC_POLL_SECONDS = 1.0
_START_POLL_SECONDS = 2.0
_STDIN_CHUNK_BYTES = 64 * 1024

PodState = Literal["running", "pending", "failed"]


@lru_cache(maxsize=1)
def _load_cluster_config() -> None:
    try:
        k8s_config.load_incluster_config()
    except k8s_config.ConfigException:
        k8s_config.load_kube_config()


def _core_api() -> k8s.CoreV1Api:
    # A new ApiClient per call, because kubernetes.stream swaps ApiClient.request for the
    # length of an exec call. A shared client would send concurrent REST calls over the
    # websocket transport of another thread's exec.
    _load_cluster_config()
    return k8s.CoreV1Api(k8s.ApiClient())


def classify_pod(pod: k8s.V1Pod) -> tuple[PodState, str]:
    """Where a sandbox Pod stands on its way to running, with a reason for logs and errors.

    An unschedulable Pod stays "pending" because Autopilot adds a node for it.
    """
    status = pod.status
    phase = status.phase if status else None
    if phase in ("Failed", "Succeeded"):
        return "failed", f"Pod phase {phase}: {status.reason or ''} {status.message or ''}".strip()

    for container_status in (status.container_statuses if status else None) or []:
        waiting = container_status.state.waiting if container_status.state else None
        if waiting and waiting.reason in _FATAL_WAITING_REASONS:
            return "failed", f"{waiting.reason}: {waiting.message or ''}".strip()
        if container_status.state and container_status.state.terminated:
            terminated = container_status.state.terminated
            return "failed", f"Container terminated: {terminated.reason or ''} (exit {terminated.exit_code})"
        if phase == "Running" and container_status.state and container_status.state.running and status.pod_ip:
            return "running", "Running"

    for condition in (status.conditions if status else None) or []:
        if condition.type == "PodScheduled" and condition.status == "False":
            return "pending", f"{condition.reason}: {condition.message or ''}".strip()
    return "pending", phase or "Pending"


def _pod_name(config_name: str) -> str:
    base = _POD_NAME_INVALID_CHARS.sub("-", config_name.lower())[:50].strip("-") or "sandbox"
    return f"{base}-{uuid.uuid4().hex[:8]}"


def _resources(config: SandboxConfig) -> k8s.V1ResourceRequirements:
    # Requests equal limits, also for burstable runs: Autopilot sets the limit to the request
    # when bursting is off, so a lower request would shrink the sandbox below config.
    limits = {"cpu": f"{config.cpu_cores:g}", "memory": f"{int(config.memory_gb * 1024)}Mi"}
    requests = dict(limits)
    if settings.SANDBOX_K8S_EPHEMERAL_STORAGE:
        limits["ephemeral-storage"] = settings.SANDBOX_K8S_EPHEMERAL_STORAGE
        requests["ephemeral-storage"] = settings.SANDBOX_K8S_EPHEMERAL_STORAGE
    return k8s.V1ResourceRequirements(requests=requests, limits=limits)


def build_pod(config: SandboxConfig, *, name: str, image: str) -> k8s.V1Pod:
    annotations = {_NAME_ANNOTATION: config.name}
    for key, value in (config.metadata or {}).items():
        if _ANNOTATION_NAME.fullmatch(key):
            annotations[f"posthog.com/{key}"] = str(value)
    env = [
        k8s.V1EnvVar(name=key, value=value)
        for key, value in (config.environment_variables or {}).items()
        if value is not None
    ]
    return k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace=settings.SANDBOX_K8S_NAMESPACE,
            labels={
                SANDBOX_POD_LABEL: "true",
                SANDBOX_NETWORK_LABEL: "blocked" if config.block_network else "open",
            },
            annotations=annotations,
        ),
        spec=k8s.V1PodSpec(
            restart_policy="Never",
            runtime_class_name=settings.SANDBOX_K8S_RUNTIME_CLASS or None,
            # The sandbox runs agent-controlled code, so it must get no cluster credentials.
            automount_service_account_token=False,
            enable_service_links=False,
            # Kubernetes stops the Pod at the TTL even when the worker that owns it is gone.
            active_deadline_seconds=config.ttl_seconds,
            termination_grace_period_seconds=5,
            containers=[
                k8s.V1Container(
                    name=_CONTAINER_NAME,
                    image=image,
                    command=["sleep", "infinity"],
                    working_dir=WORKING_DIR,
                    env=env,
                    resources=_resources(config),
                )
            ],
        ),
    )


def is_sandbox_pod_url(url: str) -> bool:
    """Whether ``url`` is the agent-server of a running sandbox Pod that this provider made.

    The SSRF guard exempts these URLs from its https and private-address rules. The exemption
    holds only for an IP literal on the agent-server port that the API server reports as the IP
    of a labeled Pod in the sandbox namespace, so a forged run state cannot aim a request at
    another in-cluster service.
    """
    try:
        parsed = urlparse(url)
        port = parsed.port
        ip = ipaddress.ip_address(parsed.hostname or "")
    except ValueError:
        return False
    if parsed.scheme != "http" or port != AGENT_SERVER_PORT or parsed.username or parsed.password:
        return False
    try:
        pods = _core_api().list_namespaced_pod(
            settings.SANDBOX_K8S_NAMESPACE,
            label_selector=f"{SANDBOX_POD_LABEL}=true",
            field_selector=f"status.podIP={ip}",
        )
    except Exception:
        logger.warning("Failed to look up the sandbox Pod for a sandbox URL", exc_info=True)
        return False
    return any(pod.status and pod.status.phase == "Running" for pod in pods.items)


class _PodExecution:
    """Adapts a Kubernetes exec websocket to the ExecutionStream protocol."""

    def __init__(self, ws: WSClient, timeout_seconds: int, sandbox_id: str):
        self._ws = ws
        self._deadline = time.monotonic() + timeout_seconds
        self._timeout_seconds = timeout_seconds
        self._sandbox_id = sandbox_id
        self._stdout: list[str] = []
        self._stderr: list[str] = []

    def _poll(self) -> str:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            self._ws.close()
            raise SandboxTimeoutError(
                f"Execution timed out after {self._timeout_seconds} seconds",
                {"sandbox_id": self._sandbox_id, "timeout_seconds": self._timeout_seconds},
                cause=RuntimeError(f"exec timed out after {self._timeout_seconds}s"),
            )
        self._ws.update(timeout=min(remaining, _EXEC_POLL_SECONDS))
        return self._read_buffers()

    def _read_buffers(self) -> str:
        # timeout=0 is required, because the default of None blocks until the next frame.
        stdout = self._ws.read_stdout(timeout=0) or ""
        stderr = self._ws.read_stderr(timeout=0) or ""
        if stdout:
            self._stdout.append(stdout)
        if stderr:
            self._stderr.append(stderr)
        return stdout

    def iter_stdout(self) -> Iterable[str]:
        while self._ws.is_open():
            chunk = self._poll()
            if chunk:
                yield chunk
        chunk = self._read_buffers()
        if chunk:
            yield chunk

    def wait(self) -> ExecutionResult:
        while self._ws.is_open():
            self._poll()
        self._read_buffers()
        try:
            exit_code = self._ws.returncode
        except Exception:
            # The API server sends no status frame when the connection drops before the process
            # exits. -1 is the same "killed before reporting" value that the other providers use.
            exit_code = -1
        return ExecutionResult(
            stdout="".join(self._stdout),
            stderr="".join(self._stderr),
            exit_code=exit_code if exit_code is not None else -1,
            error=None,
        )


class KubernetesSandbox(AgentServerLaunchMixin):
    """A sandbox Pod in the cluster that runs PostHog."""

    # Above SANDBOX_K8S_START_TIMEOUT_SECONDS, so that a slow Autopilot node scale-up surfaces
    # as the clear start-timeout error and not as an activity timeout.
    creation_timeout_seconds = 15 * 60

    id: str
    config: SandboxConfig
    _pod_ip: str | None

    def __init__(self, pod_name: str, config: SandboxConfig, pod_ip: str | None = None):
        self.id = pod_name
        self.config = config
        self._pod_ip = pod_ip

    @property
    def sandbox_url(self) -> str | None:
        if not self._pod_ip:
            return None
        host = f"[{self._pod_ip}]" if ":" in self._pod_ip else self._pod_ip
        return f"http://{host}:{AGENT_SERVER_PORT}"

    @property
    def name(self) -> str:
        return self.config.name

    @staticmethod
    def create(config: SandboxConfig) -> KubernetesSandbox:
        if config.template != SandboxTemplate.DEFAULT_BASE:
            raise SandboxProvisionError(
                "Template is not supported on the kubernetes backend",
                {"config_name": config.name, "template": config.template.value},
                cause=RuntimeError(f"no kubernetes image for template {config.template.value}"),
            )
        image = settings.SANDBOX_K8S_IMAGE
        if not image:
            raise SandboxProvisionError(
                "Kubernetes sandbox backend is not configured",
                {"config_name": config.name, "missing": "SANDBOX_K8S_IMAGE"},
                cause=RuntimeError("SANDBOX_K8S_IMAGE must name the sandbox base image for this PostHog version"),
            )
        if config.snapshot_id or config.snapshot_external_id or config.resume_snapshot_external_id:
            logger.warning(
                "Kubernetes backend ignores resume snapshots; cold-booting from the image",
                extra={"config_name": config.name},
            )
        config.snapshot_restored = False
        config.image_fallback = None

        name = _pod_name(config.name)
        try:
            api = _core_api()
            KubernetesSandbox._delete_finished_pods(api)
            api.create_namespaced_pod(settings.SANDBOX_K8S_NAMESPACE, build_pod(config, name=name, image=image))
        except Exception as e:
            # An ApiException body can quote the Pod spec, which carries the run's credentials.
            error = e.reason if isinstance(e, ApiException) else str(e)
            raise SandboxProvisionError(
                "Failed to create sandbox Pod", {"config_name": config.name, "error": str(error)}, cause=e
            )

        try:
            pod = KubernetesSandbox._wait_until_running(api, name, settings.SANDBOX_K8S_START_TIMEOUT_SECONDS)
        except Exception:
            KubernetesSandbox._delete_pod(api, name)
            raise

        logger.info(f"Created kubernetes sandbox {name} for {config.name}")
        return KubernetesSandbox(pod_name=name, config=config, pod_ip=pod.status.pod_ip)

    @staticmethod
    def _wait_until_running(api: k8s.CoreV1Api, name: str, timeout_seconds: int) -> k8s.V1Pod:
        deadline = time.monotonic() + timeout_seconds
        reason = "Pending"
        while time.monotonic() < deadline:
            pod = api.read_namespaced_pod(name, settings.SANDBOX_K8S_NAMESPACE)
            state, reason = classify_pod(pod)
            if state == "running":
                return pod
            if state == "failed":
                raise SandboxProvisionError(
                    "Sandbox Pod failed to start",
                    {"sandbox_id": name, "reason": reason},
                    cause=RuntimeError(reason),
                )
            time.sleep(_START_POLL_SECONDS)
        raise SandboxProvisionError(
            f"Sandbox Pod did not start within {timeout_seconds} seconds",
            {"sandbox_id": name, "reason": reason},
            cause=RuntimeError(reason),
        )

    @staticmethod
    def _delete_finished_pods(api: k8s.CoreV1Api) -> None:
        # A worker that timed out or crashed leaves its Failed or Succeeded Pod behind, with the
        # run credentials in its env. The sandbox Role has no deletecollection, so delete by name.
        for phase in ("Failed", "Succeeded"):
            try:
                pods = api.list_namespaced_pod(
                    settings.SANDBOX_K8S_NAMESPACE,
                    label_selector=f"{SANDBOX_POD_LABEL}=true",
                    field_selector=f"status.phase={phase}",
                )
                for pod in pods.items:
                    KubernetesSandbox._delete_pod(api, pod.metadata.name)
            except Exception:
                logger.exception(f"Failed to clean up {phase} sandbox Pods")

    @staticmethod
    def _delete_pod(api: k8s.CoreV1Api, name: str) -> None:
        try:
            api.delete_namespaced_pod(name, settings.SANDBOX_K8S_NAMESPACE, grace_period_seconds=0)
        except ApiException as e:
            if e.status != 404:
                logger.exception(f"Failed to delete sandbox Pod {name}")

    @staticmethod
    def get_by_id(sandbox_id: str) -> KubernetesSandbox:
        try:
            pod = _core_api().read_namespaced_pod(sandbox_id, settings.SANDBOX_K8S_NAMESPACE)
        except ApiException as e:
            if e.status != 404:
                raise
            raise SandboxNotFoundError(
                f"Sandbox {sandbox_id} not found", {"sandbox_id": sandbox_id, "error": str(e.reason)}, cause=e
            )
        annotations = pod.metadata.annotations or {}
        config = SandboxConfig(name=annotations.get(_NAME_ANNOTATION) or f"sandbox-{sandbox_id}")
        return KubernetesSandbox(pod_name=sandbox_id, config=config, pod_ip=pod.status.pod_ip if pod.status else None)

    def get_status(self) -> SandboxStatus:
        try:
            pod = _core_api().read_namespaced_pod(self.id, settings.SANDBOX_K8S_NAMESPACE)
        except ApiException as e:
            if e.status == 404:
                return SandboxStatus.SHUTDOWN
            raise
        state, _reason = classify_pod(pod)
        return SandboxStatus.RUNNING if state == "running" else SandboxStatus.SHUTDOWN

    def is_running(self) -> bool:
        return self.get_status() == SandboxStatus.RUNNING

    def _raise_unless_running(self) -> None:
        if not self.is_running():
            raise SandboxNotRunningError(
                "Sandbox not in running state.",
                {"sandbox_id": self.id},
                cause=RuntimeError(f"Sandbox {self.id} is not running"),
            )

    def _open_exec(self, command: list[str], *, stdin: bool) -> WSClient:
        return k8s_stream(
            _core_api().connect_get_namespaced_pod_exec,
            self.id,
            settings.SANDBOX_K8S_NAMESPACE,
            container=_CONTAINER_NAME,
            command=command,
            stdin=stdin,
            stdout=True,
            stderr=True,
            tty=False,
            _preload_content=False,
        )

    def _run(self, command: list[str], timeout_seconds: int | None, stdin: bytes | None = None) -> ExecutionResult:
        timeout = timeout_seconds or self.config.default_execution_timeout_seconds
        try:
            ws = self._open_exec(command, stdin=stdin is not None)
            if stdin is not None:
                for start in range(0, len(stdin), _STDIN_CHUNK_BYTES):
                    ws.write_stdin(stdin[start : start + _STDIN_CHUNK_BYTES])
            return _PodExecution(ws, timeout, self.id).wait()
        except SandboxTimeoutError:
            raise
        except Exception as e:
            redacted_error = redact_sandbox_command(str(e))
            # Provider exceptions can echo the shell command, so avoid exc_info here.
            logger.error(  # noqa: TRY400
                "Failed to execute command", extra={"sandbox_id": self.id, "redacted_error": redacted_error}
            )
            raise SandboxExecutionError(
                "Failed to execute command",
                {"sandbox_id": self.id, "command": redact_sandbox_command(" ".join(command)), "error": redacted_error},
                cause=RuntimeError(redacted_error),
            )

    def execute(self, command: str, timeout_seconds: int | None = None) -> ExecutionResult:
        self._raise_unless_running()
        return self._run(["bash", "-c", command], timeout_seconds)

    def execute_stream(self, command: str, timeout_seconds: int | None = None) -> ExecutionStream:
        self._raise_unless_running()
        timeout = timeout_seconds or self.config.default_execution_timeout_seconds
        try:
            ws = self._open_exec(["bash", "-c", command], stdin=False)
        except Exception as e:
            raise SandboxExecutionError(
                "Failed to execute command",
                {"sandbox_id": self.id, "command": redact_sandbox_command(command), "error": str(e)},
                cause=e,
            )
        return _PodExecution(ws, timeout, self.id)

    def write_file(self, path: str, payload: bytes, timeout_seconds: int | None = None) -> ExecutionResult:
        self._raise_unless_running()
        target = shlex.quote(path)
        temp = shlex.quote(f"{path}.tmp-{uuid.uuid4().hex}")
        # head -c reads exactly the payload length, because the exec websocket cannot close
        # stdin on its own. The temp file and mv keep readers from seeing a partial file.
        script = f'umask 077 && mkdir -p "$(dirname {target})" && head -c {len(payload)} > {temp} && mv {temp} {target}'
        return self._run(["bash", "-c", script], timeout_seconds, stdin=payload)

    def get_connect_credentials(self) -> AgentServerResult:
        self._raise_unless_running()
        if self.sandbox_url is None:
            pod = _core_api().read_namespaced_pod(self.id, settings.SANDBOX_K8S_NAMESPACE)
            self._pod_ip = pod.status.pod_ip if pod.status else None
        url = self.sandbox_url
        if url is None:
            raise RuntimeError(f"Sandbox {self.id} has no Pod IP")
        logger.info(f"Got connect credentials for sandbox {self.id}: {url}")
        return AgentServerResult(url=url, token=None)

    def create_preview_connect_credentials(self, port: int, user_metadata: dict[str, Any]) -> AgentServerResult:
        raise NotImplementedError("Kubernetes sandboxes do not support preview connect tokens")

    def setup_repository(self, repository: str) -> ExecutionResult:
        """No-op: repository setup is handled by agent-server."""
        return ExecutionResult(stdout="", stderr="", exit_code=0, error=None)

    def is_git_clean(self, repository: str) -> tuple[bool, str]:
        result = self.execute(f"cd {shlex.quote(sandbox_repo_path(repository))} && git status --porcelain")
        return not result.stdout.strip(), result.stdout

    def execute_task(
        self, task_id: str, run_id: str, repository: str | None = None, create_pr: bool = True
    ) -> ExecutionResult:
        """No-op: task execution is handled by agent-server."""
        return ExecutionResult(stdout="", stderr="", exit_code=0, error=None)

    def create_snapshot(self, *, timeout_seconds: int | None = None) -> str:
        raise SnapshotCreationError(
            "Resume snapshots are not supported on the kubernetes backend",
            {"sandbox_id": self.id},
            cause=NotImplementedError("kubernetes resume snapshots"),
        )

    def create_directory_snapshot(self, path: str) -> str:
        raise SnapshotCreationError(
            "Resume snapshots are not supported on the kubernetes backend",
            {"sandbox_id": self.id, "path": path},
            cause=NotImplementedError("kubernetes resume snapshots"),
        )

    def prune_snapshot_heavy_dirs(self, path: str) -> None:
        """No-op: this backend takes no snapshots."""

    @staticmethod
    def delete_snapshot(external_id: str) -> None:
        logger.info(f"Ignoring delete for snapshot {external_id}; the kubernetes backend takes no snapshots")

    def destroy(self) -> None:
        try:
            _core_api().delete_namespaced_pod(self.id, settings.SANDBOX_K8S_NAMESPACE, grace_period_seconds=0)
            logger.info(f"Destroyed kubernetes sandbox {self.id}")
        except ApiException as e:
            if e.status == 404:
                return
            raise SandboxCleanupError(
                f"Failed to destroy sandbox: {e.reason}", {"sandbox_id": self.id, "error": str(e.reason)}, cause=e
            )
