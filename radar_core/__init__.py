"""Zero-AI-inside multi-source reader and deterministic filter engine adapted from Horizon."""

import warnings

warnings.filterwarnings(
    "ignore",
    message=r".*SOCKS support in urllib3.*",
    module=r"urllib3\.contrib\.socks",
)

__version__ = "0.2.0"
