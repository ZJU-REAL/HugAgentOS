"""Docker deployments with object storage mount through the controller's FUSE worker."""

import os

import httpx
from core.foundation.infra.network.outbound_http import tls_context
from core.workspace.files.constants import MOUNT_REVISION_TAG
from core.workspace.files.storage.entries import validate_key
from core.workspace.sandbox.ownership import mount_owner_options
from core.workspace.sandbox.spaces.transport_base import SpaceTransport
from fastapi import HTTPException

EPOCH_TAG = "hugagent-mount-epoch"
SKILL_METADATA_TTL_S = 30


class ObjectFsTransport(SpaceTransport):
    name = "object-fs"

    def volume(self, grant):
        from opensandbox.models.sandboxes import OSSFS

        backend = os.getenv("STORAGE_TYPE", "local").lower()
        if backend not in ("s3", "oss", "obs"):
            raise HTTPException(503, "Unsupported storage provider")
        prefix = backend.upper()
        endpoint = os.getenv(prefix + "_ENDPOINT", "")
        bucket = os.getenv(prefix + "_BUCKET", "")
        access = os.getenv(prefix + ("_ACCESS_KEY_ID" if backend == "oss" else "_ACCESS_KEY"), "")
        secret = os.getenv(
            prefix + ("_ACCESS_KEY_SECRET" if backend == "oss" else "_SECRET_KEY"), ""
        )
        if not all((endpoint, bucket, access, secret)):
            raise HTTPException(503, "Object mount configuration is incomplete")
        key_prefix = os.getenv("OSS_KEY_PREFIX", "").strip("/") if backend == "oss" else ""
        path = "/".join(part for part in (key_prefix, grant.prefix.rstrip("/")) if part)
        validate_key(path)
        # Spaces are edited from both sides, so nothing is cached. Skills only change
        # when republished: caching metadata briefly saves a round trip per open.
        ttl = SKILL_METADATA_TTL_S if grant.kind == "skills" else 0
        options = [
            "hugagent_driver=s3fs",
            "allow_other",
            *mount_owner_options(),
            "umask=0022",
            f"stat_cache_expire={ttl}",
            f"attr_timeout={ttl}",
            f"entry_timeout={ttl}",
            "negative_timeout=0",
        ]
        if backend == "oss":
            options.append("sigv2")
        else:
            options.extend(["sigv4", "endpoint=" + os.getenv(prefix + "_REGION", "us-east-1")])
            if backend == "s3":
                options.append("use_path_request_style")
        if not grant.writable:
            options.append("ro")
        return self._volume(
            grant,
            sub_path=path,
            ossfs=OSSFS(
                bucket=bucket,
                endpoint=endpoint,
                version="1.0",
                access_key_id=access,
                access_key_secret=secret,
                options=options,
            ),
        )

    async def ensure(self, sandbox, actor, info, grants, *, domain, api_key):
        metadata = info.metadata or {}
        epoch = metadata.get(EPOCH_TAG)
        if not epoch:
            raise HTTPException(503, "挂载控制器尚未就绪，工作区已保留")
        # Controller identity does not imply sandbox or FUSE-owner health.
        # Every use checks the live mounts, including after a sandbox restart.
        volumes = [self.volume(grant) for grant in grants]
        base = domain if "://" in domain else "http://" + domain
        headers = {"OPEN-SANDBOX-API-KEY": api_key} if api_key else {}
        async with httpx.AsyncClient(
            timeout=90, trust_env=False, verify=tls_context(trust_env=False)
        ) as client:
            response = await client.post(
                base.rstrip("/") + "/v1/sandboxes/" + str(sandbox.id) + "/space-mounts/ensure",
                headers=headers,
                json={
                    "actor": actor,
                    "revision": metadata[MOUNT_REVISION_TAG],
                    "volumes": [v.model_dump(mode="json", by_alias=True) for v in volumes],
                },
            )
        if response.status_code == 409:
            raise HTTPException(409, "文件挂载权限或配置已变更，沙盒和工作区已保留，请联系管理员")
        if response.status_code != 200:
            raise HTTPException(503, "文件挂载恢复失败，沙盒和工作区已保留，请重试")
        if response.json().get("epoch") != epoch:
            raise HTTPException(503, "挂载控制器正在重启，请重试")
