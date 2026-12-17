import hashlib
import itertools
from types import SimpleNamespace
from typing import Any

import pytest
from unittest.mock import MagicMock, patch

from django.test import override_settings

from kubernetes.client.rest import ApiException
from parameterized import parameterized

from products.tasks.backend.exceptions import SandboxNotFoundError, SandboxProvisionError, SandboxTimeoutError
from products.tasks.backend.logic.services.kubernetes_sandbox import (
    SANDBOX_NETWORK_LABEL,
    KubernetesSandbox,
    classify_pod,
    is_sandbox_pod_url,
)
from products.tasks.backend.logic.services.sandbox import (
    SandboxConfig,
    SandboxStatus,
    get_sandbox_class,
    get_sandbox_class_for_sandbox_id,
)

MODULE = "products.tasks.backend.logic.services.kubernetes_sandbox"
IMAGE = "ghcr.io/posthog/posthog-sandbox-base@sha256:abc"


def _pod(
    phase: str = "Running",
    pod_ip: str | None = "10.8.0.12",
    waiting_reason: str | None = None,
    terminated: bool = False,
    unschedulable: bool = False,
) -> SimpleNamespace:
    state = SimpleNamespace(
        waiting=SimpleNamespace(reason=waiting_reason, message="detail") if waiting_reason else None,
        terminated=SimpleNamespace(reason="Error", exit_code=137) if terminated else None,
        running=SimpleNamespace() if not (waiting_reason or terminated) and phase == "Running" else None,
    )
    conditions = (
        [SimpleNamespace(type="PodScheduled", status="False", reason="Unschedulable", message="0/0 nodes")]
        if unschedulable
        else []
    )
    container_statuses = [] if unschedulable else [SimpleNamespace(state=state)]
    return SimpleNamespace(
        metadata=SimpleNamespace(annotations={"posthog.com/sandbox-name": "scout-run"}),
        status=SimpleNamespace(
            phase=phase,
            pod_ip=pod_ip,
            reason=None,
            message=None,
            container_statuses=container_statuses,
            conditions=conditions,
        ),
    )


class FakeExec:
    """Stands in for kubernetes' WSClient: serves queued output frames, then closes."""

    def __init__(self, stdout: list[str] | None = None, stderr: str = "", exit_code: int = 0, never_closes=False):
        self._stdout = list(stdout or [])
        self._stderr = stderr
        self._exit_code = exit_code
        self._never_closes = never_closes
        self.stdin = b""
        self.closed = False

    def is_open(self) -> bool:
        return not self.closed and (self._never_closes or bool(self._stdout))

    def update(self, timeout: float = 0) -> None:
        pass

    def read_stdout(self, timeout: float | None = None) -> str:
        assert timeout == 0, "read_stdout without timeout=0 blocks until the next frame"
        return self._stdout.pop(0) if self._stdout else ""

    def read_stderr(self, timeout: float | None = None) -> str:
        assert timeout == 0, "read_stderr without timeout=0 blocks until the next frame"
        stderr, self._stderr = self._stderr, ""
        return stderr

    def write_stdin(self, data: bytes) -> None:
        self.stdin += data

    def close(self) -> None:
        self.closed = True

    @property
    def returncode(self) -> int:
        return self._exit_code


def _running_sandbox() -> KubernetesSandbox:
    return KubernetesSandbox(pod_name="scout-run-1a2b3c4d", config=SandboxConfig(name="scout-run"), pod_ip="10.8.0.12")


class TestProviderSelection:
    @override_settings(SANDBOX_PROVIDER="kubernetes", DEBUG=False)
    def test_kubernetes_provider_is_selected_outside_debug(self):
        assert get_sandbox_class() is KubernetesSandbox
        # Reapers and cleanup hold only the persisted id, which is a Pod name here.
        assert get_sandbox_class_for_sandbox_id("scout-run-1a2b3c4d") is KubernetesSandbox


class TestClassifyPod:
    @parameterized.expand(
        [
            ("running", _pod(), "running"),
            # Autopilot adds a node for an unschedulable Pod, so failing here would fail every cold start.
            ("unschedulable while a node scales up", _pod(phase="Pending", unschedulable=True), "pending"),
            ("pulling the image", _pod(phase="Pending", waiting_reason="ContainerCreating"), "pending"),
            ("image pull backoff", _pod(phase="Pending", waiting_reason="ImagePullBackOff"), "failed"),
            ("container terminated", _pod(terminated=True), "failed"),
            ("pod failed", _pod(phase="Failed"), "failed"),
            ("running without an ip yet", _pod(pod_ip=None), "pending"),
        ]
    )
    def test_classify_pod(self, _name: str, pod: SimpleNamespace, expected: str):
        assert classify_pod(pod)[0] == expected


class TestCreate:
    def _create(self, config: SandboxConfig, *, pods: list[SimpleNamespace]) -> tuple[KubernetesSandbox, MagicMock]:
        api = MagicMock()
        api.read_namespaced_pod.side_effect = pods
        with patch(f"{MODULE}._core_api", return_value=api), patch(f"{MODULE}.time.sleep"):
            sandbox = KubernetesSandbox.create(config)
        return sandbox, api

    @parameterized.expand(
        [
            ("fixed size", False, {"cpu": "4", "memory": "16384Mi"}),
            ("burstable", True, {"cpu": "4", "memory": "16384Mi"}),
        ]
    )
    @override_settings(SANDBOX_K8S_IMAGE=IMAGE, SANDBOX_K8S_RUNTIME_CLASS="gvisor", SANDBOX_K8S_EPHEMERAL_STORAGE="")
    def test_create_submits_an_isolated_pod(self, _name: str, burstable: bool, expected_requests: dict[str, str]):
        config = SandboxConfig(
            name="Scout_Run",
            environment_variables={"POSTHOG_API_URL": "http://localhost:8010", "GITHUB_TOKEN": "tok"},
            metadata={"task_id": "t1"},
            cpu_cores=4,
            memory_gb=16,
            burstable_resources=burstable,
            cpu_request_cores=0.5,
            memory_request_mb=1024,
        )
        sandbox, api = self._create(config, pods=[_pod(phase="Pending", unschedulable=True), _pod()])

        namespace, pod = api.create_namespaced_pod.call_args.args
        spec = pod.spec
        container = spec.containers[0]
        assert namespace == "posthog-sandboxes"
        assert spec.runtime_class_name == "gvisor"
        assert spec.automount_service_account_token is False
        assert spec.active_deadline_seconds == config.ttl_seconds
        assert container.image == IMAGE
        # No host.docker.internal rewrite: in a cluster, URLs are already reachable as given.
        assert {e.name: e.value for e in container.env} == config.environment_variables
        assert container.resources.limits == {"cpu": "4", "memory": "16384Mi"}
        assert container.resources.requests == expected_requests
        assert pod.metadata.labels[SANDBOX_NETWORK_LABEL] == "open"
        assert pod.metadata.name.startswith("scout-run-")
        assert sandbox.sandbox_url == "http://10.8.0.12:8080"

    @override_settings(SANDBOX_K8S_IMAGE=IMAGE)
    def test_network_blocked_sandbox_is_labeled_for_the_deny_all_policy(self):
        _sandbox, api = self._create(SandboxConfig(name="run", block_network=True), pods=[_pod()])
        pod = api.create_namespaced_pod.call_args.args[1]
        assert pod.metadata.labels[SANDBOX_NETWORK_LABEL] == "blocked"

    @override_settings(SANDBOX_K8S_IMAGE=None)
    def test_create_refuses_to_guess_an_image(self):
        api = MagicMock()
        with patch(f"{MODULE}._core_api", return_value=api), pytest.raises(SandboxProvisionError):
            KubernetesSandbox.create(SandboxConfig(name="run"))
        api.create_namespaced_pod.assert_not_called()

    @override_settings(SANDBOX_K8S_IMAGE=IMAGE)
    def test_a_failed_start_deletes_the_pod(self):
        api = MagicMock()
        api.read_namespaced_pod.return_value = _pod(phase="Pending", waiting_reason="ImagePullBackOff")
        with patch(f"{MODULE}._core_api", return_value=api), pytest.raises(SandboxProvisionError):
            KubernetesSandbox.create(SandboxConfig(name="run"))
        name = api.create_namespaced_pod.call_args.args[1].metadata.name
        assert api.delete_namespaced_pod.call_args.args[:2] == (name, "posthog-sandboxes")

    @override_settings(SANDBOX_K8S_IMAGE=IMAGE)
    def test_create_deletes_leftover_finished_pods_first_and_survives_a_failed_cleanup(self):
        events: list[str] = []
        api = MagicMock()
        api.list_namespaced_pod.side_effect = lambda *_a, field_selector, **_k: SimpleNamespace(
            items=[SimpleNamespace(metadata=SimpleNamespace(name=f"old-{field_selector.split('=')[1].lower()}"))]
        )
        api.delete_namespaced_pod.side_effect = lambda name, *_a, **_k: events.append(f"delete {name}")
        api.create_namespaced_pod.side_effect = lambda *_a, **_k: events.append("create")
        api.read_namespaced_pod.return_value = _pod()
        with patch(f"{MODULE}._core_api", return_value=api):
            KubernetesSandbox.create(SandboxConfig(name="run"))
        assert events == ["delete old-failed", "delete old-succeeded", "create"]
        selectors = [call.kwargs["label_selector"] for call in api.list_namespaced_pod.call_args_list]
        assert selectors == ["posthog.com/tasks-sandbox=true"] * 2

        api.list_namespaced_pod.side_effect = ApiException(status=403, reason="Forbidden")
        api.create_namespaced_pod.reset_mock()
        with patch(f"{MODULE}._core_api", return_value=api):
            KubernetesSandbox.create(SandboxConfig(name="run"))
        api.create_namespaced_pod.assert_called_once()


class TestExec:
    def _run(self, fake: FakeExec, call: Any) -> Any:
        with (
            patch.object(KubernetesSandbox, "is_running", return_value=True),
            patch.object(KubernetesSandbox, "_open_exec", return_value=fake) as open_exec,
        ):
            return call(_running_sandbox()), open_exec

    def test_execute_collects_output_and_exit_code(self):
        fake = FakeExec(stdout=["hello ", "world"], stderr="warn", exit_code=3)
        result, _ = self._run(fake, lambda sandbox: sandbox.execute("echo hi"))
        assert (result.stdout, result.stderr, result.exit_code) == ("hello world", "warn", 3)

    def test_execute_stream_yields_output_as_it_arrives(self):
        fake = FakeExec(stdout=["line 1\n", "line 2\n"])
        stream, _ = self._run(fake, lambda sandbox: sandbox.execute_stream("tail log"))
        assert list(stream.iter_stdout()) == ["line 1\n", "line 2\n"]
        assert stream.wait().stdout == "line 1\nline 2\n"

    def test_execute_times_out_and_closes_the_exec(self):
        fake = FakeExec(never_closes=True)
        clock = itertools.count(start=0, step=5)
        with patch(f"{MODULE}.time.monotonic", side_effect=lambda: next(clock)), pytest.raises(SandboxTimeoutError):
            self._run(fake, lambda sandbox: sandbox.execute("sleep 999", timeout_seconds=1))
        assert fake.closed

    def test_write_file_streams_the_whole_payload_to_stdin(self):
        payload = bytes(range(256)) * 600  # spans several stdin chunks
        fake = FakeExec()
        _result, open_exec = self._run(fake, lambda sandbox: sandbox.write_file("/tmp/workspace/a b.json", payload))
        # Compare digests, because pytest's diff of two large byte strings takes minutes.
        assert hashlib.sha256(fake.stdin).hexdigest() == hashlib.sha256(payload).hexdigest()
        script = open_exec.call_args.args[0][2]
        assert f"head -c {len(payload)} " in script
        assert open_exec.call_args.kwargs == {"stdin": True}


class TestStatusAndLookup:
    def test_deleted_pod_reports_shutdown(self):
        api = MagicMock()
        api.read_namespaced_pod.side_effect = ApiException(status=404, reason="Not Found")
        with patch(f"{MODULE}._core_api", return_value=api):
            assert _running_sandbox().get_status() == SandboxStatus.SHUTDOWN

    @parameterized.expand([("not found", 404, SandboxNotFoundError), ("server error", 500, ApiException)])
    def test_get_by_id_maps_only_a_missing_pod_to_not_found(self, _name: str, status: int, expected: type[Exception]):
        api = MagicMock()
        api.read_namespaced_pod.side_effect = ApiException(status=status, reason="boom")
        with patch(f"{MODULE}._core_api", return_value=api), pytest.raises(expected) as raised:
            KubernetesSandbox.get_by_id("pod-1")
        assert type(raised.value) is expected

    @parameterized.expand(
        [
            ("labeled running pod", "http://10.8.0.12:8080", True),
            ("ip of no sandbox pod", "http://10.8.0.99:8080", False),
            ("another port on the pod", "http://10.8.0.12:5432", False),
            ("https", "https://10.8.0.12:8080", False),
            ("hostname instead of pod ip", "http://posthog-web.posthog:8080", False),
            ("userinfo", "http://user:pass@10.8.0.12:8080", False),
        ]
    )
    def test_is_sandbox_pod_url_trusts_only_sandbox_pod_ips(self, _name: str, url: str, expected: bool):
        def list_namespaced_pod(namespace: str, *, label_selector: str, field_selector: str) -> SimpleNamespace:
            known = namespace == "posthog-sandboxes" and label_selector == "posthog.com/tasks-sandbox=true"
            matches = known and field_selector == "status.podIP=10.8.0.12"
            return SimpleNamespace(items=[_pod()] if matches else [])

        api = MagicMock()
        api.list_namespaced_pod.side_effect = list_namespaced_pod
        with patch(f"{MODULE}._core_api", return_value=api):
            assert is_sandbox_pod_url(url) is expected
