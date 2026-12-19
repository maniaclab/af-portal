"""
This module supports the JupyterLab service

Functionality:
===============

1. The start_notebook_maintenance method starts a thread for removing expired notebooks
2. The deploy_notebook method lets a user deploy a notebook onto our Kubernetes cluster
3. The get_notebook function lets a user get data for a single notebook
4. The get_notebooks function lets a user get data for all of a user's notebooks
5. The remove_notebook function lets a user remove a notebook
6. The list_notebooks function returns a list of the names of all currently running notebooks
7. The get_gpu_availability function lets a user know which GPU products are available for use

Dependencies:
===============

1. A portal.conf configuration file (af-portal/portal/secrets/portal.conf)
2. Kubernetes credentials: a kubeconfig file specified in portal.conf, else the file at the default location (~/.kube/config), else the pod's in-cluster ServiceAccount

Example usage:
===============

Example #1:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> from pprint import pprint
>>> notebook = jupyterlab.get_notebook('example-notebook-1')
>>> pprint(notebook)

Example #2:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> from pprint import pprint
>>> notebooks = jupyterlab.get_notebooks('my-username')
>>> pprint(notebooks)

Example #3:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> from pprint import pprint
>>> settings = {
'notebook_name': 'MyNotebook',
'notebook_id': 'mynotebook',
'image': 'ml-platform:latest',
'owner': 'myusername',
'owner_uid': 2468,
'globus_id': 'alphanumeric string with hyphens',
'cpu_request': 1,
'cpu_limit': 2,
'memory_request': '1Gi',
'memory_limit': '2Gi',
'gpu_request': 1,
'gpu_limit': 1,
'gpu_memory': 4864,
'hours_remaining': 168
}
>>> jupyterlab.deploy_notebook(**settings)
>>> notebook = jupyterlab.get_notebook('mynotebook', url=True)
>>> pprint(notebook)

Example #4:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> help(jupyterlab)
>>> help(jupyterlab.deploy_notebook)
>>> help(jupyterlab.get_notebook)
>>> help(jupyterlab.get_notebooks)

Example #5:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> from pprint import pprint
>>> avail = jupyterlab.get_gpu_availability()
>>> pprint(avail)
>>> gpu1 = jupyterlab.get_gpu_availability(product='NVIDIA-A100-SXM4-40GB')
>>> pprint(gpu1)
>>> gpu2 = jupyterlab.get_gpu_availability(memory=4864)
>>> pprint(gpu2)

Example #6:

cd <path>/<to>/af-portal
python
>>> from portal import jupyterlab
>>> jupyterlab.list_notebooks()
"""

import datetime
import math
import os
import re
import threading
import time
import urllib
from base64 import b64encode

import yaml
from jinja2 import Environment, FileSystemLoader
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.utils.quantity import parse_quantity

from portal.app import app, logger

# Hard ceiling on notebook lifetime, enforced twice: decorators.validate_notebook
# rejects any requested duration above this, and deploy_notebook additionally
# sets the pod's activeDeadlineSeconds to this same cap so the kubelet kills
# the pod regardless of what hours_remaining the request-time validation let
# through (a backstop independent of application-level logic).
MAX_LIFETIME_HOURS = 72

namespace = app.config.get("NAMESPACE")


def load_kubernetes_config(kubeconfig):
    """Loads the Kubernetes client configuration.

    An explicit kubeconfig file wins. Otherwise config.load_config() uses
    ~/.kube/config when it exists (local development) and falls back to the
    pod's in-cluster ServiceAccount token (deployment), so the deployed portal
    authenticates with a scoped, auto-rotated ServiceAccount instead of a
    long-lived credential baked into a Secret.
    """
    if kubeconfig:
        config.load_kube_config(config_file=kubeconfig)
        logger.info(f"Loaded kubeconfig from file {kubeconfig}")
    else:
        config.load_config()
        logger.info("Loaded default kubeconfig or in-cluster config")


load_kubernetes_config(app.config.get("KUBECONFIG"))

# Shared across every CoreV1Api/NetworkingV1Api call in this module. Each
# ApiClient() owns its own urllib3 connection pool, so constructing a fresh
# one per request (as this module previously did) leaks sockets/memory under
# the frequent polling from /jupyterlab/get_notebooks.
api_client = client.ApiClient()


_maintenance_lock = threading.Lock()
_maintenance_started = False


def run_notebook_maintenance():
    """Delete every expired JupyterLab notebook. A single sweep that returns,
    so it can run either from the in-process loop or as a one-shot K8s CronJob
    (portal.notebook_maintenance)."""
    api = client.CoreV1Api(api_client)
    pods = api.list_namespaced_pod(namespace, label_selector="k8s-app=jupyterlab").items
    for pod in pods:
        exp_date = get_expiration_date(pod)
        if exp_date and exp_date < datetime.datetime.now(datetime.UTC):
            logger.info(f"Notebook {pod.metadata.name} has expired")
            remove_notebook(pod.metadata.name)


def _notebook_maintenance():
    while True:
        run_notebook_maintenance()
        time.sleep(1800)


def start_notebook_maintenance():
    # Called from @app.before_request (once per HTTP request), so it must be
    # idempotent: without this guard every request leaked a new infinite-loop
    # thread. Safe with gunicorn --workers=1; scaling workers starts one
    # maintenance thread per worker process (see downtime.start_scheduler).
    global _maintenance_started

    with _maintenance_lock:
        if _maintenance_started:
            return

        # daemon so the never-terminating loop can't block process shutdown.
        threading.Thread(
            target=_notebook_maintenance,
            name="notebook-maintenance",
            daemon=True,
        ).start()
        # Only mark started after start() succeeds, so a failed start can retry.
        _maintenance_started = True

    logger.info("Started notebook maintenance")


def deploy_notebook(**settings):
    """
    Deploys a Jupyter notebook on our Kubernetes cluster.

    Function parameters:
    (All settings are required.)

    notebook_name: (string) The display name of the notebook
    notebook_id: (string) A unique name for the notebook
    image: (string) The Docker image that will be run in the pod's container
    owner: (string) The username of the notebook's owner
    owner_uid: (integer) The numeric ID of the notebook's owner
    globus_id: (string) The Globus ID of the notebook's owner
    cpu_request: (integer) The number of CPU cores to request from the k8s cluster
    cpu_limit: (integer) The max number of CPU cores that can be allocated to this pod
    memory_request: (string) The amount of memory to request from the k8s cluster (e.g. '1Gi')
    memory_limit: (string) The max amount of memory that can be allocated to this pod
    gpu_request: (integer) The number of GPU instances to request from the k8s cluster
    gpu_limit: (integer) The max number of GPU instances that can be allocated to this pod
    gpu_product: (string) Selects a GPU product based on name
    hours_remaining: (integer) The duration of the notebook in hours
    """
    settings["namespace"] = namespace
    settings["domain_name"] = app.config["DOMAIN_NAME"]
    settings["active_deadline_seconds"] = MAX_LIFETIME_HOURS * 3600
    settings["token"] = b64encode(os.urandom(32)).decode()
    settings["start_script"] = "/usr/local/bin/SetupPrivateJupyterLab.sh"
    settings["notebook_id"] = sanitize_k8s_pod_name(settings["notebook_id"])
    templates = Environment(loader=FileSystemLoader("portal/templates/jupyterlab"))
    api = client.CoreV1Api(api_client)
    # Ensure the shared krb5.conf ConfigMap exists before the pod references it
    # as a volume. It holds identical content for every notebook, so it is a
    # single namespace-scoped object (create-or-patch) rather than one per pod,
    # and remove_notebook intentionally leaves it in place for other notebooks.
    template = templates.get_template("configmap.yaml")
    configmap = yaml.safe_load(template.render(**settings))
    try:
        api.create_namespaced_config_map(namespace=namespace, body=configmap)
    except ApiException as e:
        if e.status == 409:
            api.patch_namespaced_config_map(
                name=configmap["metadata"]["name"],
                namespace=namespace,
                body=configmap,
            )
        else:
            raise
    # Store the JupyterLab token in a secret. Created before the pod, which
    # reads JUPYTER_TOKEN from it.
    template = templates.get_template("secret.yaml")
    secret = yaml.safe_load(template.render(**settings))
    # api.create_namespaced_secret(namespace=namespace, body=secret)
    try:
        api.create_namespaced_secret(namespace=namespace, body=secret)
    except ApiException as e:
        if e.status == 409:
            api.patch_namespaced_secret(
                name=secret["metadata"]["name"],
                namespace=namespace,
                body=secret,
            )
        else:
            raise
    # Create a pod for the notebook (the notebook runs as a container inside the pod)
    template = templates.get_template("pod.yaml")
    pod = yaml.safe_load(template.render(**settings))
    api.create_namespaced_pod(namespace=namespace, body=pod)
    # Create a service for the pod
    template = templates.get_template("service.yaml")
    service = yaml.safe_load(template.render(**settings))
    # api.create_namespaced_service(namespace=namespace, body=service)
    try:
        api.create_namespaced_service(namespace=namespace, body=service)
    except ApiException as e:
        if e.status == 409:
            # A leftover service with this name may still be a NodePort, and a
            # patch can't turn it into a ClusterIP while its nodePort is set,
            # so replace it.
            api.delete_namespaced_service(
                name=service["metadata"]["name"], namespace=namespace
            )
            api.create_namespaced_service(namespace=namespace, body=service)
        else:
            raise
    # Create an ingress for the service (gives the notebook its own domain name and public key certificate)
    api = client.NetworkingV1Api(api_client)
    template = templates.get_template("ingress.yaml")
    ingress = yaml.safe_load(template.render(**settings))
    # api.create_namespaced_ingress(namespace=namespace, body=ingress)
    try:
        api.create_namespaced_ingress(namespace=namespace, body=ingress)
    except ApiException as e:
        if e.status == 409:
            api.patch_namespaced_ingress(
                name=ingress["metadata"]["name"],
                namespace=namespace,
                body=ingress,
            )
        else:
            raise
    logger.info("Deployed notebook {}".format(settings["notebook_name"]))


def get_notebook(name=None, pod=None, **options):
    """
    Looks up a notebook by name or by pod. Returns a dict.

    Function parameters:
    (Either a name or a pod is required to look up a notebook.)

    name: (string) The name of the notebook
    pod: (object) The pod object returned by the kubernetes client
    log: (boolean) When log is True, the pod log is included in the dict that gets returned
    url: (boolean) When url is True, the notebook URL is included in the dict that gets returned
    """
    api = client.CoreV1Api(api_client)
    if pod is None:
        pod = api.read_namespaced_pod(name=name.lower(), namespace=namespace)
    notebook = {}
    try:
        notebook["id"] = pod.metadata.name
        notebook["name"] = pod.metadata.labels.get("notebook-name")
        notebook["namespace"] = namespace
        notebook["owner"] = pod.metadata.labels.get("owner")
        notebook["image"] = pod.spec.containers[0].image
        notebook["node"] = pod.spec.node_name
        notebook["node_selector"] = pod.spec.node_selector
        notebook["pod_status"] = pod.status.phase
        notebook["creation_date"] = pod.metadata.creation_timestamp.isoformat()
        expiration_date = get_expiration_date(pod)
        time_remaining = expiration_date - datetime.datetime.now(datetime.UTC)
        notebook["expiration_date"] = expiration_date.isoformat()
        notebook["hours_remaining"] = int(time_remaining.total_seconds() / 3600)
        notebook["requests"] = pod.spec.containers[0].resources.requests
        notebook["limits"] = pod.spec.containers[0].resources.limits
        notebook["conditions"] = [
            {
                "type": c.type,
                "status": c.status,
                "timestamp": c.last_transition_time.isoformat(),
            }
            for c in pod.status.conditions
        ]
        notebook["conditions"].sort(
            key=lambda cond: {
                "PodScheduled": 0,
                "Initialized": 1,
                "PodReadyToStartContainers": 2,
                "ContainersReady": 3,
                "Ready": 4,
            }.get(cond["type"])
        )
        events = api.list_namespaced_event(
            namespace=namespace,
            field_selector=f"involvedObject.uid={pod.metadata.uid}",
        ).items
        notebook["events"] = [
            {
                "message": e.message,
                "timestamp": e.last_timestamp.isoformat() if e.last_timestamp else None,
            }
            for e in events
        ]
        if pod.spec.node_name:
            node = api.read_node(pod.spec.node_name)
            if node.metadata.labels.get("gpu") == "true":
                notebook["gpu"] = {
                    "product": node.metadata.labels["nvidia.com/gpu.product"],
                    "memory": node.metadata.labels["nvidia.com/gpu.memory"] + "Mi",
                }
        if pod.metadata.deletion_timestamp is None:
            if next(
                filter(
                    lambda c: c.type == "Ready" and c.status == "True",
                    pod.status.conditions,
                ),
                None,
            ):
                log = api.read_namespaced_pod_log(
                    pod.metadata.name, namespace=namespace
                )
                notebook["status"] = (
                    "Ready"
                    if re.search("Jupyter.*is running at", log)
                    else "Starting notebook..."
                )
            else:
                notebook["status"] = "Pending"
        else:
            notebook["status"] = "Removing notebook..."
        # Optional fields
        if options.get("log") is True and "log" in locals():
            notebook["log"] = log
        if options.get("url") is True and pod.metadata.deletion_timestamp is None:
            token = api.read_namespaced_secret(pod.metadata.name, namespace).data[
                "token"
            ]
            notebook["url"] = "https://{}.{}?{}".format(
                pod.metadata.name,
                app.config["DOMAIN_NAME"],
                urllib.parse.urlencode({"token": token}),
            )
    except Exception as e:  # noqa: BLE001 -- deliberately broad: any failure assembling notebook info should still return the partial notebook dict
        logger.error("Caught exception in creating notebook information: %s", e)
    return notebook


def get_notebooks(owner=None, **options):
    """
    Retrieves a user's notebooks, or the notebooks for all users. Returns an array of dicts.

    Function parameters:
    (All parameters are optional.)

    owner: (string) The username of the owner. When owner is None, the function returns all notebooks for all users.
    log: (boolean) When log is True, the pod log is included in the dict that gets returned
    url: (boolean) When url is True, the notebook URL is included in the dict that gets returned
    """
    notebooks = []
    api = client.CoreV1Api(api_client)
    pods = api.list_namespaced_pod(
        namespace,
        label_selector=(
            "k8s-app=jupyterlab"
            if owner is None
            else f"k8s-app=jupyterlab,owner={owner}"
        ),
    ).items
    for pod in pods:
        try:
            notebook = get_notebook(pod=pod, **options)
            logger.info("Notebook: %s", notebook)
            notebooks.append(notebook)
        except Exception as err:  # noqa: BLE001 -- deliberately broad: one bad pod should not stop the rest of the list from being built
            logger.error(
                f"Error adding notebook {pod.metadata.name} to array.\n{err!s}"
            )
    return notebooks


def list_notebooks():
    """Returns a list of the names of all notebooks in the namespace."""
    api = client.CoreV1Api(api_client)
    pods = api.list_namespaced_pod(
        namespace=namespace, label_selector="k8s-app=jupyterlab"
    ).items
    return [pod.metadata.name for pod in pods]


def remove_notebook(name):
    """Removes a notebook from the namespace, and all Kubernetes objects associated with the notebook."""
    try:
        id = name.lower()
        api = client.CoreV1Api(api_client)
        api.delete_namespaced_pod(id, namespace)
        api.delete_namespaced_service(id, namespace)
        api.delete_namespaced_secret(id, namespace)
        api = client.NetworkingV1Api(api_client)
        api.delete_namespaced_ingress(id, namespace)
        logger.info(f"Removed notebook {id} from namespace {namespace}")
        return True
    except Exception as err:  # noqa: BLE001 -- deliberately broad: any failure during teardown should be reported, not propagated, since the caller only needs a success/failure signal
        logger.error(str(err))
        return False


def notebook_name_available(name):
    """Returns a boolean indicating whether a notebook name is available for use."""
    api = client.CoreV1Api(api_client)
    pods = api.list_namespaced_pod(
        namespace, field_selector=f"metadata.name={name.lower()}"
    )
    return len(pods.items) == 0


def generate_notebook_name(owner):
    """Returns a default notebook name that is available for use, e.g. testuser-notebook-3."""
    for i in range(1, 20):
        notebook_name = f"{owner}-notebook-{i}"
        if notebook_name_available(notebook_name):
            return notebook_name
    return None


def supported_cpu_images():
    """Returns a tuple of Docker images that are supported by the JupyterLab service for CPU-only notebooks."""
    return (
        "hub.opensciencegrid.org/usatlas/ml-platform-cpu:latest",
        "hub.opensciencegrid.org/usatlas/ml-platform-cpu:2026.8",
        "hub.opensciencegrid.org/usatlas/ml-platform:2026.3",
    )


def supported_gpu_images():
    """Returns a tuple of Docker images that are supported by the JupyterLab service for GPU notebooks."""
    return (
        "hub.opensciencegrid.org/usatlas/ml-platform-gpu:latest",
        "hub.opensciencegrid.org/usatlas/ml-platform-gpu:2026.8",
        "hub.opensciencegrid.org/usatlas/ml-platform:2026.3",
    )


def supported_images():
    """Returns a tuple of all Docker images supported by the JupyterLab service, CPU and GPU combined."""
    # analysis-dask-uc images are valid for backend deployment but currently hidden from the form's dropdowns
    return tuple(dict.fromkeys(supported_cpu_images() + supported_gpu_images())) + (
        "hub.opensciencegrid.org/usatlas/analysis-dask-uc:main",
        "hub.opensciencegrid.org/usatlas/analysis-dask-uc:dev",
    )


def get_gpu_availability(product=None, memory=None):
    """
    Looks up a GPU product by its product name or memory cache size, and gets its availability.
    When this function is called without arguments, it gets the availability of every GPU product.
    Returns a list of dicts.

    Function parameters:
    (Both parameters are optional.)

    product: (string) The GPU product name
    memory: (int) The GPU memory cache size in megabytes (e.g. 40536)

    Algorithm for getting GPU availability:

    1. Create a hash map of GPUs grouped by their product name.
    2. Get a set of Kubernetes nodes that have GPU support.
        a. If a product name or cache size is specified, get the set of nodes that supports the product.
        b. If no product name or cache size is specified, get the set of all nodes that are labeled gpu=true.
    3. Iterate over the set of Kubernetes nodes.
        a. Get the GPU that is used by the node.
        b. Update the hash map.
            i. If the GPU is not in our hash map, add its name, cache size, and count to the hash map.
            ii. If the GPU is in our hash map, increase its count.
        b. Get the set of pods running on this node.
        c. Iterate over the set of pods
            i. Add up all the pod requests for this GPU
        d. To calculate availability, subtract the total number of requests for this GPU from the total number of instances
           <Number of available GPU instances> = <Number of GPU instances> - <Number of GPU requests>
    4. Get the hash map values as a list. Sort the list. Each entry in the list gives the availability of a unique GPU product.
       Return the sorted list of dicts.
    """
    gpus = {}
    api = client.CoreV1Api(api_client)
    if product:
        nodes = api.list_node(
            label_selector=f"gpu=true,nvidia.com/gpu.product={product}"
        )
    elif memory:
        nodes = api.list_node(label_selector=f"gpu=true,nvidia.com/gpu.memory={memory}")
    else:
        nodes = api.list_node(label_selector="nvidia.com/gpu.product")
    for node in nodes.items:
        # A cordoned or tainted node can never actually schedule a notebook
        # pod, so it must contribute nothing to availability -- otherwise its
        # full, untouched capacity is counted as free headroom.
        if node.spec.unschedulable:
            continue
        if node.spec.taints and any(
            taint.effect in ("NoSchedule", "NoExecute") for taint in node.spec.taints
        ):
            continue
        product = node.metadata.labels["nvidia.com/gpu.product"]
        memory = int(node.metadata.labels["nvidia.com/gpu.memory"])
        count = int(node.metadata.labels["nvidia.com/gpu.count"])
        if product not in gpus:
            gpus[product] = {
                "mem_request_max": 0,
                "cpu_request_max": 0,
                "product": product,
                "memory": memory,
                "count": count,
                "total_requests": 0,
            }
        else:
            gpus[product]["count"] += count
        gpu = gpus[product]
        pods = api.list_pod_for_all_namespaces(
            field_selector="spec.nodeName={},status.phase!={},status.phase!={}".format(
                node.metadata.name, "Succeeded", "Failed"
            )
        ).items
        mem_request = 0
        cpu_request = 0
        gpu_request = 0
        for pod in pods:
            for container in pod.spec.containers:
                requests = container.resources.requests
                if requests:
                    gpu["total_requests"] += int(requests.get("nvidia.com/gpu", 0))
                    gpu_request += int(requests.get("nvidia.com/gpu", 0))
                    mem_request += parse_quantity(requests.get("memory", 0))
                    cpu_request += parse_quantity(requests.get("cpu", 0))
        # count in max only when there are at least 1 gpu available. the limitation is this guard is only safe if the requested
        # gpu is not more than 1.
        if int(node.status.allocatable["nvidia.com/gpu"]) > gpu_request:
            mem_request_max = math.floor(
                (parse_quantity(node.status.allocatable["memory"]) - mem_request)
                / (1024 * 1024 * 1024)
            )
            cpu_request_max = math.floor(
                parse_quantity(node.status.allocatable["cpu"]) - cpu_request
            )
            gpu["mem_request_max"] = max(gpu["mem_request_max"], mem_request_max)
            gpu["cpu_request_max"] = max(gpu["cpu_request_max"], cpu_request_max)
        gpu["available"] = max(gpu["count"] - gpu["total_requests"], 0)
    return sorted(gpus.values(), key=lambda gpu: gpu["memory"])


def get_expiration_date(pod):
    """Returns the expiration date of the pod."""
    pattern = re.compile(r"ttl-\d+")
    if pattern.match(pod.metadata.labels["time2delete"]):
        hours = int(pod.metadata.labels["time2delete"].split("-")[1])
        return pod.metadata.creation_timestamp + datetime.timedelta(hours=hours)
    return None


def get_pod(name):
    """Looks up a Kubernetes pod by its name and returns a pod object."""
    try:
        api = client.CoreV1Api(api_client)
        return api.read_namespaced_pod(name=name, namespace=namespace)
    except Exception:  # noqa: BLE001 -- deliberately broad: any lookup failure (including not-found) means "no such pod" to callers
        return None


def sanitize_k8s_pod_name(name: str, max_length: int = 63) -> str:
    """
    Sanitize a string to be a valid Kubernetes pod name.

    - Converts to lowercase.
    - Replaces invalid characters with '-'.
    - Ensures it starts and ends with an alphanumeric character.
    - Trims to the maximum allowed length (default: 63).

    Parameters:
        name (str): The original pod name.
        max_length (int): Maximum allowed length for Kubernetes pod names (default: 63).

    Returns:
        str: A valid Kubernetes pod name.
    """
    # Convert to lowercase
    name = name.lower()

    # Replace invalid characters (anything other than lowercase letters, numbers, or '-') with '-'
    name = re.sub(r"[^a-z0-9-]", "-", name)

    # Remove leading or trailing hyphens
    name = name.strip("-")

    # Truncate to max length
    name = name[:max_length]

    # Ensure it doesn't end with a hyphen after truncation
    name = name.rstrip("-")

    # If the name is empty after sanitization, default to a valid name
    return name if name else "default-pod"
