"""Inject credential-isolated object mount helper into each sandbox Pod."""
import json
import os
import re

def apply_object_volumes(pod_spec, volumes):
    objects = [v for v in volumes if v.ossfs is not None]
    if not objects:
        return volumes
    names = ("OPENSANDBOX_SPACE_MOUNT_IMAGE", "HUGAGENT_SPACE_SECRET_NAME",
             "HUGAGENT_SPACE_ENDPOINT", "HUGAGENT_SPACE_BUCKET", "HUGAGENT_SPACE_PREFIX")
    config = {k: os.environ.get(k, "") for k in names}
    if not all(config.values()):
        raise ValueError("Controlled object mount configuration is incomplete")
    if pod_spec.get("shareProcessNamespace") or pod_spec.get("hostPID"):
        raise ValueError("Object mounts require private process namespaces")
    pod_spec["shareProcessNamespace"] = False
    pod_spec["automountServiceAccountToken"] = False
    specs, roots = [], set()
    for volume in objects:
        obj = volume.ossfs
        # Spaces mount at /workspace/{myspace,teamspace}/<id>; skills (read-only)
        # at /workspace/.skills/{shared,own} from the skills prefix.
        match = re.fullmatch(r"/workspace/(myspace|teamspace|\.skills)/([A-Za-z0-9_-]{1,128})", volume.mount_path)
        prefix = volume.sub_path or ""
        base = config["HUGAGENT_SPACE_PREFIX"].rstrip("/")
        if match and match[1] == ".skills":
            # Read-only: the shared skills at .../shared, one user's own at .../own.
            expected = {"shared": rf"{re.escape(base)}/skills/shared",
                        "own": rf"{re.escape(base)}/skills/users/[A-Za-z0-9._-]{{1,64}}"}.get(match[2])
            valid = bool(expected and re.fullmatch(expected, prefix) and volume.read_only)
        else:
            valid = bool(match and prefix.startswith(base + "/spaces/"))
        if not valid or any(p in ("", ".", "..") for p in prefix.split("/")):
            raise ValueError("Invalid authorized space path")
        if (obj.bucket != config["HUGAGENT_SPACE_BUCKET"] or obj.endpoint != config["HUGAGENT_SPACE_ENDPOINT"]
                or obj.access_key_id != "server-managed" or obj.access_key_secret != "server-managed"
                or obj.options):
            raise ValueError("Object mounts require fixed server credentials and options")
        roots.add(match[1])
        # Spaces are edited from both sides, so nothing is cached. Skills change only
        # when republished: their metadata is cached briefly (SKILL_METADATA_TTL_S
        # in the backend's object_fs transport), saving a round trip per file open.
        specs.append({"path": volume.mount_path, "prefix": prefix, "read_only": volume.read_only,
                      "cache_ttl": 30 if match[1] == ".skills" else 0})
    if len({s["path"] for s in specs}) != len(specs):
        raise ValueError("Duplicate object mount destination")
    mounts = pod_spec["containers"][0].setdefault("volumeMounts", [])
    if any(m["mountPath"].rstrip("/") in ("/workspace", "/workspace/myspace", "/workspace/teamspace",
                                          "/workspace/.skills") for m in mounts):
        raise ValueError("Space root conflicts with another volume")
    pod_volumes = pod_spec.setdefault("volumes", [])
    helper_mounts = []
    for root in sorted(roots):
        # Kubernetes volume names are DNS labels: no leading dot.
        name, path = "hugagent-" + root.lstrip("."), "/workspace/" + root
        if any(v["name"] == name for v in pod_volumes):
            raise ValueError("Reserved space volume name")
        pod_volumes.append({"name": name, "emptyDir": {}})
        mounts.append({"name": name, "mountPath": path, "mountPropagation": "HostToContainer"})
        helper_mounts.append({"name": name, "mountPath": path, "mountPropagation": "Bidirectional"})
    pod_volumes.append({"name": "hugagent-space-credentials", "secret": {
        "secretName": config["HUGAGENT_SPACE_SECRET_NAME"], "defaultMode": 256,
        "items": [{"key": "accessKeyID", "path": "access"}, {"key": "secretAccessKey", "path": "secret"}]}})
    helper_mounts.append({"name": "hugagent-space-credentials", "mountPath": "/run/space-credentials", "readOnly": True})
    pod_spec.setdefault("initContainers", []).append({
        "restartPolicy": "Always",
        "name": "space-mount", "image": config["OPENSANDBOX_SPACE_MOUNT_IMAGE"],
        "env": [{"name": "SPACE_MOUNTS", "value": json.dumps(specs)},
                {"name": "S3_ENDPOINT", "value": config["HUGAGENT_SPACE_ENDPOINT"]},
                {"name": "S3_BUCKET", "value": config["HUGAGENT_SPACE_BUCKET"]},
                {"name": "S3_REGION", "value": os.environ.get("HUGAGENT_SPACE_REGION", "us-east-1")}],
        "volumeMounts": helper_mounts,
        # Kubernetes requires privileged for Bidirectional propagation.
        "securityContext": {"privileged": True, "runAsUser": 0, "runAsGroup": 0},
        "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                      "limits": {"cpu": "1", "memory": "512Mi"}},
        "startupProbe": {"exec": {"command": ["python3", "/opt/space-mount.py", "check"]},
                         "periodSeconds": 2, "timeoutSeconds": 2, "failureThreshold": 90},
        "readinessProbe": {"exec": {"command": ["python3", "/opt/space-mount.py", "check"]},
                          "periodSeconds": 2, "timeoutSeconds": 2, "failureThreshold": 1}})
    return [v for v in volumes if v.ossfs is None]
