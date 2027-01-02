"""插件落到这台机器上时要一并就位的本机资产。"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from typing import Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

def _bundled_site_template() -> Optional[Path]:
    # src/backend/features/desktop/local/plugins/assets.py → parents[6] = 仓库根
    candidate = Path(__file__).resolve().parents[6] / "docker" / "sandbox" / "site-template"
    return candidate if (candidate / "init-react-site.sh").is_file() else None

def site_template_home() -> Path:
    from core.foundation.config.data_dir import local_data_dir
    return Path(os.environ.get("SITE_TEMPLATE_HOME", str(local_data_dir() / "site-template")))

def provision_site_template() -> bool:
    """把建站模板铺到 ``SITE_TEMPLATE_HOME``；已就绪时只刷新 init 脚本。"""
    source = _bundled_site_template()
    if source is None:
        logger.warning("[device-assets] 安装包内未找到站点模板（docker/sandbox/site-template/）")
        return False
    home = site_template_home()
    try:
        home.mkdir(parents=True, exist_ok=True)
        if not (home / "init-react-site.sh").is_file():
            shutil.copytree(
                source / "react-vite",
                home / "react-vite",
                ignore=shutil.ignore_patterns("node_modules"),
                dirs_exist_ok=True,
            )
        shutil.copy2(source / "init-react-site.sh", home / "init-react-site.sh")
        os.chmod(home / "init-react-site.sh", 0o755)
    except OSError as exc:
        logger.warning("[device-assets] 站点模板铺入失败：%s", exc)
        return False
    return True

# 插件 slug → 它在本机需要的资产。值是动作本身，返回是否就绪。
_PROVISIONERS: Dict[str, Callable[[], bool]] = {"sites": provision_site_template}

def provision_for(slug: str) -> bool:
    """铺这个插件声明的本机资产，返回是否就绪（没声明 / 无需铺也算就绪）。"""
    from core.foundation.config.local_mode import local_mode_enabled
    provision = _PROVISIONERS.get(str(slug or ""))
    if provision is None or not local_mode_enabled():
        return True
    ready = provision()
    if not ready:
        logger.warning("[device-assets] 插件 %s 的本机资产未就绪", slug)
    return ready

def provision_present_plugins(db) -> List[str]:
    """给这台机器上已有的插件补齐本机资产，返回就绪的 slug。"""
    from core.foundation.harness.registry import device_catalog
    from core.foundation.db.models import InstalledPlugin
    # 只问登记表里那几个 slug 在不在，不把整张表和整份云端投影都物化出来。
    present = {
        row[0]
        for row in db.query(InstalledPlugin.slug)
        .filter(InstalledPlugin.slug.in_(sorted(_PROVISIONERS)))
        .distinct()
    }
    present.update(entry["slug"] for entry in device_catalog.plugin_entries() if entry["slug"] in _PROVISIONERS)
    return [slug for slug in sorted(present) if provision_for(slug)]
