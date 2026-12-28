"""Horizon Radar 核心引擎（零 AI 内置的多源内容抓取、过滤与本地归档底座）。"""

import warnings

# 上游依赖导入 urllib3 时，在未安装 PySocks 的环境下会输出无害的 SOCKS 支持提示，这里统一静默以保持 CLI/MCP 输出干净。
warnings.filterwarnings(
    "ignore",
    message=r".*SOCKS support in urllib3.*",
    module=r"urllib3\.contrib\.socks",
)

__version__ = "0.2.0"
