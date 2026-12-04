from typing import List

from .handlers import router, setup_routers

__version__ = "1.0.0"

__all__: List[str] = [
    "__version__",
    "router",
    "setup_routers",
]