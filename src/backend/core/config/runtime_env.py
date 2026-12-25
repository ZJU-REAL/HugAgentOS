"""Environment-only paths available before database initialization."""
import os
from pathlib import Path


def local_data_dir() -> Path:
    """本机部署的数据根（``HUGAGENT_HOME``，由桌面壳注入）：库、能力文件、备份、快照都在其下。

    默认值只在这里写一次，别处不要再抄 ``os.getenv``。
    """
    return Path(os.getenv("HUGAGENT_HOME", str(Path.home() / ".hugagent"))).expanduser()
