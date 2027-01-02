"""Whether a path stays inside the directories one call may touch."""

from __future__ import annotations

import ntpath
import posixpath

from core.workspace.sandbox.path_rules import paths


def containment_error(
    path: str, *, root: str | None = None, additional_roots: tuple[str, ...] = ()
) -> str | None:
    """路径必须落在工作目录内（或调用方显式给出的其它目录内）。

    ``root`` 是这次调用的工作目录——本机形态下就是这个会话自己的目录。不传时退回
    部署级的工作区根（容器里会话隔离由执行服务自己做）。``additional_roots`` 留给
    "用户显式指定"的位置：绑定的本地项目文件夹、已授权的目录。

    返回错误字符串表示拒绝，``None`` 表示通过。只看目录包含；文件工具自己的路径规则
    （``/myspace/``、相对路径）见 ``resolution.validate_workspace_path``。
    """
    base = root or paths.WORKSPACE
    if not path or not isinstance(path, str):
        return "path 必须为非空字符串"
    pathmod = ntpath if ntpath.splitdrive(base)[0] else posixpath
    if ".." in path.replace("\\", "/").split("/"):
        return f"path 不允许包含 ..: {path}"
    target = pathmod.normcase(pathmod.normpath(path))
    for allowed in (base, *additional_roots):
        allowed_root = pathmod.normcase(pathmod.normpath(allowed))
        try:
            if pathmod.commonpath([allowed_root, target]) == allowed_root:
                return None
        except ValueError:
            continue
    return f"path 必须在 {base}/ 下: {path}"
