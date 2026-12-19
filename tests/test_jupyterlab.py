"""Unit tests for portal.jupyterlab's Kubernetes client lifecycle."""

import datetime
import sys
import threading
import types
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

PORTAL_DIR = Path(__file__).parent.parent / "portal"


def _install_fake_portal_app():
    """Stub portal/portal.app so portal.jupyterlab can be imported without a
    real portal.conf or Flask app (mirrors the bypass conftest.py uses for
    portal.downtime, but jupyterlab imports portal.app directly)."""
    fake_portal = types.ModuleType("portal")
    fake_portal.__path__ = [str(PORTAL_DIR)]
    sys.modules.setdefault("portal", fake_portal)

    fake_app_module = types.ModuleType("portal.app")
    fake_app = MagicMock()
    fake_app.config = {"NAMESPACE": "af-jupyter"}
    fake_app_module.app = fake_app
    fake_app_module.logger = MagicMock()
    sys.modules["portal.app"] = fake_app_module


@pytest.fixture(scope="module")
def jupyterlab():
    _install_fake_portal_app()
    with patch("kubernetes.config.load_config"):
        import portal.jupyterlab as jupyterlab_module
    return jupyterlab_module


class TestNotebookMaintenanceGuard:
    """start_notebook_maintenance() is called from @app.before_request, i.e.
    once per HTTP request. It must be idempotent so it starts the maintenance
    thread exactly once instead of leaking one infinite-loop thread per request
    (the request-amplified thread leak that OOM-killed the pod)."""

    def test_repeated_calls_start_exactly_one_daemon_thread(
        self, jupyterlab, monkeypatch
    ):
        jupyterlab._maintenance_started = False
        threads = []

        def fake_thread(*args, **kwargs):
            handle = MagicMock()
            threads.append((kwargs, handle))
            return handle

        monkeypatch.setattr(jupyterlab.threading, "Thread", fake_thread)

        for _ in range(50):
            jupyterlab.start_notebook_maintenance()

        assert len(threads) == 1
        # daemon so the never-terminating loop can't block process shutdown
        assert threads[0][0].get("daemon") is True
        threads[0][1].start.assert_called_once()

    def test_concurrent_calls_start_exactly_one_thread(self, jupyterlab, monkeypatch):
        """Two requests racing into the function must still start one thread;
        the lock makes the check-and-set atomic."""
        jupyterlab._maintenance_started = False
        real_thread_cls = threading.Thread  # capture before patching Thread
        started = []

        def fake_thread(*args, **kwargs):
            started.append(MagicMock())
            return started[-1]

        monkeypatch.setattr(jupyterlab.threading, "Thread", fake_thread)

        barrier = threading.Barrier(8)

        def worker():
            barrier.wait()
            jupyterlab.start_notebook_maintenance()

        racers = [real_thread_cls(target=worker) for _ in range(8)]
        for racer in racers:
            racer.start()
        for racer in racers:
            racer.join()

        assert len(started) == 1


class TestRunNotebookMaintenance:
    """run_notebook_maintenance() is the single-pass sweep shared by the
    in-process loop and the af-notebook-maintenance CronJob: it deletes only
    expired notebooks and returns (no infinite loop)."""

    def test_removes_only_expired_notebooks_in_one_pass(self, jupyterlab, monkeypatch):
        past = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)
        future = datetime.datetime(2999, 1, 1, tzinfo=datetime.UTC)

        expired = MagicMock()
        expired.metadata.name = "old-notebook"
        alive = MagicMock()
        alive.metadata.name = "fresh-notebook"
        no_ttl = MagicMock()
        no_ttl.metadata.name = "no-ttl-notebook"

        fake_api = MagicMock()
        fake_api.list_namespaced_pod.return_value.items = [expired, alive, no_ttl]
        monkeypatch.setattr(
            jupyterlab.client, "CoreV1Api", lambda api_client=None: fake_api
        )

        expirations = {id(expired): past, id(alive): future, id(no_ttl): None}
        monkeypatch.setattr(
            jupyterlab, "get_expiration_date", lambda pod: expirations[id(pod)]
        )

        removed = []
        monkeypatch.setattr(
            jupyterlab, "remove_notebook", lambda name: removed.append(name)
        )

        jupyterlab.run_notebook_maintenance()

        assert removed == ["old-notebook"]


class TestSharedApiClient:
    def test_corev1api_calls_reuse_the_same_api_client(self, jupyterlab, monkeypatch):
        """Every client.CoreV1Api() call site should share one ApiClient
        instead of constructing (and leaking) a new one per call."""
        seen_api_clients = []

        def fake_corev1api(api_client=None):
            seen_api_clients.append(api_client)
            mock_api = MagicMock()
            mock_api.list_namespaced_pod.return_value.items = []
            return mock_api

        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", fake_corev1api)

        jupyterlab.list_notebooks()
        jupyterlab.notebook_name_available("some-notebook")

        assert len(seen_api_clients) == 2
        assert seen_api_clients[0] is not None
        assert seen_api_clients[0] is seen_api_clients[1]


class TestLoadKubernetesConfig:
    """The portal authenticates with an explicit kubeconfig file when one is
    configured, and otherwise lets the client library pick ~/.kube/config
    (local development) or the pod's in-cluster ServiceAccount (deployment)."""

    def test_explicit_kubeconfig_file_is_loaded(self, jupyterlab, monkeypatch):
        load_kube_config = MagicMock()
        load_config = MagicMock()
        monkeypatch.setattr(jupyterlab.config, "load_kube_config", load_kube_config)
        monkeypatch.setattr(jupyterlab.config, "load_config", load_config)

        jupyterlab.load_kubernetes_config("/path/to/kubeconfig")

        load_kube_config.assert_called_once_with(config_file="/path/to/kubeconfig")
        load_config.assert_not_called()

    @pytest.mark.parametrize("kubeconfig", [None, ""])
    def test_no_kubeconfig_falls_back_to_default_or_incluster(
        self, jupyterlab, monkeypatch, kubeconfig
    ):
        load_kube_config = MagicMock()
        load_config = MagicMock()
        monkeypatch.setattr(jupyterlab.config, "load_kube_config", load_kube_config)
        monkeypatch.setattr(jupyterlab.config, "load_config", load_config)

        jupyterlab.load_kubernetes_config(kubeconfig)

        load_config.assert_called_once_with()
        load_kube_config.assert_not_called()


def _make_node(
    name,
    product="NVIDIA-GeForce-RTX-2080-Ti",
    gpu_count=2,
    gpu_memory_mib=11264,
    allocatable_memory="10Gi",
    allocatable_cpu="4",
    unschedulable=False,
    taints=None,
):
    """Build a fake V1Node with just the fields get_gpu_availability reads.

    capacity is set equal to allocatable by default, since real nodes only
    differ by the small system/kube-reserved slice; tests that need to prove
    allocatable (not capacity) is used override capacity explicitly.
    """
    resources = {
        "nvidia.com/gpu": str(gpu_count),
        "memory": allocatable_memory,
        "cpu": allocatable_cpu,
    }
    return SimpleNamespace(
        metadata=SimpleNamespace(
            name=name,
            labels={
                "nvidia.com/gpu.product": product,
                "nvidia.com/gpu.memory": str(gpu_memory_mib),
                "nvidia.com/gpu.count": str(gpu_count),
            },
        ),
        spec=SimpleNamespace(unschedulable=unschedulable, taints=taints),
        status=SimpleNamespace(capacity=dict(resources), allocatable=dict(resources)),
    )


def _make_pod(gpu_request=0, memory_request=None, cpu_request=None):
    requests = {}
    if gpu_request:
        requests["nvidia.com/gpu"] = str(gpu_request)
    if memory_request:
        requests["memory"] = memory_request
    if cpu_request:
        requests["cpu"] = cpu_request
    container = SimpleNamespace(resources=SimpleNamespace(requests=requests))
    return SimpleNamespace(spec=SimpleNamespace(containers=[container]))


def _fake_api(nodes, pods_by_node):
    api = MagicMock()
    api.list_node.return_value = SimpleNamespace(items=nodes)

    def list_pods(field_selector=None, **kwargs):
        node_name = field_selector.split(",")[0].split("=", 1)[1]
        return SimpleNamespace(items=pods_by_node.get(node_name, []))

    api.list_pod_for_all_namespaces.side_effect = list_pods
    return api


class TestGpuAvailability:
    """dajiang-nn (af-jupyter) sat Pending indefinitely because the portal's
    pre-submission check (decorators.py) trusted get_gpu_availability, which
    counted a cordoned node's full, untouched capacity as free headroom."""

    def test_excludes_cordoned_node_from_availability(self, jupyterlab, monkeypatch):
        schedulable = _make_node("g003", allocatable_memory="10Gi", allocatable_cpu="4")
        cordoned = _make_node(
            "g007",
            allocatable_memory="10Gi",
            allocatable_cpu="4",
            unschedulable=True,
            taints=[
                SimpleNamespace(
                    key="node.kubernetes.io/unschedulable", effect="NoSchedule"
                )
            ],
        )
        pods_by_node = {
            "g003": [_make_pod(gpu_request=1, memory_request="8Gi", cpu_request="1")],
            "g007": [],
        }
        api = _fake_api([schedulable, cordoned], pods_by_node)
        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", lambda api_client=None: api)

        result = jupyterlab.get_gpu_availability(product="NVIDIA-GeForce-RTX-2080-Ti")

        gpu = result[0]
        assert gpu["count"] == 2  # only g003's instances; g007 excluded entirely
        assert gpu["available"] == 1  # 2 - 1 requested, on g003 alone
        assert (
            gpu["mem_request_max"] == 2
        )  # g003's headroom (10Gi-8Gi); not g007's idle 10Gi
        assert gpu["cpu_request_max"] == 3

    def test_uses_allocatable_not_capacity_for_headroom(self, jupyterlab, monkeypatch):
        node = _make_node("g003", allocatable_memory="8Gi", allocatable_cpu="4")
        # Every real node's capacity exceeds its allocatable by the
        # kubelet/system-reserved slice; headroom must be computed against
        # allocatable, the actual schedulable ceiling.
        node.status.capacity["memory"] = "10Gi"
        node.status.capacity["cpu"] = "6"
        api = _fake_api([node], {"g003": []})
        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", lambda api_client=None: api)

        result = jupyterlab.get_gpu_availability(product="NVIDIA-GeForce-RTX-2080-Ti")

        gpu = result[0]
        assert gpu["mem_request_max"] == 8
        assert gpu["cpu_request_max"] == 4


NOTEBOOK_SETTINGS = {
    "notebook_name": "My Notebook",
    "notebook_id": "alice-notebook-1",
    "image": "example.org/ml-platform:latest",
    "owner": "alice",
    "owner_uid": 12345,
    "globus_id": "00000000-0000-0000-0000-000000000000",
    "cpu_request": 1,
    "cpu_limit": 2,
    "memory_request": "4Gi",
    "memory_limit": "8Gi",
    "gpu_request": 0,
    "gpu_limit": 0,
    "gpu_product": "",
    "hours_remaining": 24,
}


class TestNotebookExposure:
    """Notebooks must be reachable only through their TLS ingress, keep their
    token out of the pod spec, and mount only the owner's own /home and /data."""

    @pytest.fixture
    def deployed(self, jupyterlab, monkeypatch):
        """Run deploy_notebook against mocked Kubernetes APIs; return the call log."""
        monkeypatch.chdir(PORTAL_DIR.parent)
        monkeypatch.setitem(
            jupyterlab.app.config, "DOMAIN_NAME", "notebook.example.org"
        )
        monkeypatch.setattr(jupyterlab, "namespace", "af-jupyter")
        calls = []

        def recorder(name):
            def record(*args, **kwargs):
                calls.append((name, kwargs.get("body")))

            return record

        core = MagicMock()
        for method in (
            "create_namespaced_config_map",
            "create_namespaced_secret",
            "create_namespaced_pod",
            "create_namespaced_service",
        ):
            setattr(core, method, recorder(method))
        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", lambda *a, **k: core)
        monkeypatch.setattr(
            jupyterlab.client, "NetworkingV1Api", lambda *a, **k: MagicMock()
        )
        monkeypatch.setattr(jupyterlab.os, "urandom", lambda n: b"\x01" * n)

        jupyterlab.deploy_notebook(**dict(NOTEBOOK_SETTINGS))
        return calls

    @staticmethod
    def _body(calls, method):
        return next(body for name, body in calls if name == method)

    def test_service_is_cluster_ip(self, deployed):
        assert (
            self._body(deployed, "create_namespaced_service")["spec"]["type"]
            == "ClusterIP"
        )

    def test_token_is_not_in_the_pod_spec(self, deployed):
        token = self._body(deployed, "create_namespaced_secret")["stringData"][
            "jupyter-token"
        ]
        pod = self._body(deployed, "create_namespaced_pod")
        assert token not in yaml.safe_dump(pod)
        env = {e["name"]: e for e in pod["spec"]["containers"][0]["env"]}
        assert env["JUPYTER_TOKEN"]["valueFrom"]["secretKeyRef"] == {
            "name": "alice-notebook-1",
            "key": "jupyter-token",
        }

    def test_secret_keeps_the_url_token_and_adds_the_pod_token(self, deployed):
        secret = self._body(deployed, "create_namespaced_secret")
        assert secret["data"]["token"] == secret["stringData"]["jupyter-token"]

    def test_secret_is_created_before_the_pod(self, deployed):
        order = [name for name, _ in deployed]
        assert order.index("create_namespaced_secret") < order.index(
            "create_namespaced_pod"
        )

    def test_only_the_owners_home_and_data_are_mounted(self, deployed):
        pod = self._body(deployed, "create_namespaced_pod")
        mounts = {m["name"]: m for m in pod["spec"]["containers"][0]["volumeMounts"]}
        assert mounts["nfs-home"]["mountPath"] == "/home/alice"
        assert mounts["nfs-home"]["subPath"] == "alice"
        assert mounts["ceph-data"]["mountPath"] == "/data/alice"
        assert mounts["ceph-data"]["subPath"] == "alice"

    def test_leftover_service_is_replaced_not_patched(self, jupyterlab, monkeypatch):
        monkeypatch.chdir(PORTAL_DIR.parent)
        monkeypatch.setitem(
            jupyterlab.app.config, "DOMAIN_NAME", "notebook.example.org"
        )
        monkeypatch.setattr(jupyterlab, "namespace", "af-jupyter")
        core = MagicMock()
        core.create_namespaced_service.side_effect = [
            jupyterlab.ApiException(status=409),
            None,
        ]
        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", lambda *a, **k: core)
        monkeypatch.setattr(
            jupyterlab.client, "NetworkingV1Api", lambda *a, **k: MagicMock()
        )

        jupyterlab.deploy_notebook(**dict(NOTEBOOK_SETTINGS))

        core.delete_namespaced_service.assert_called_once_with(
            name="alice-notebook-1", namespace="af-jupyter"
        )
        assert core.create_namespaced_service.call_count == 2
        core.patch_namespaced_service.assert_not_called()


class TestDeployNotebookPodResources:
    def test_pod_resource_quantities_are_strings(self, jupyterlab, monkeypatch):
        """deploy_notebook() renders pod.yaml through yaml.safe_load; int CPU/GPU
        settings must still reach create_namespaced_pod as strings, since the
        kubernetes client rejects non-string resource quantities."""
        mock_api = MagicMock()
        monkeypatch.setattr(jupyterlab.client, "CoreV1Api", lambda *_: mock_api)
        monkeypatch.setattr(
            jupyterlab.client, "NetworkingV1Api", lambda *_: MagicMock()
        )
        monkeypatch.setitem(jupyterlab.app.config, "DOMAIN_NAME", "af.example.org")
        monkeypatch.chdir(PORTAL_DIR.parent)

        jupyterlab.deploy_notebook(
            notebook_name="MyNotebook",
            notebook_id="mynotebook",
            image="ml-platform:latest",
            owner="myusername",
            owner_uid=2468,
            globus_id="globus-id",
            cpu_request=1,
            cpu_limit=2,
            memory_request="1Gi",
            memory_limit="2Gi",
            gpu_request=0,
            gpu_limit=0,
            gpu_product=None,
            hours_remaining=8,
        )

        pod = mock_api.create_namespaced_pod.call_args.kwargs["body"]
        resources = pod["spec"]["containers"][0]["resources"]
        for section in ("limits", "requests"):
            for name, quantity in resources[section].items():
                assert isinstance(quantity, str), f"{section}.{name}={quantity!r}"
