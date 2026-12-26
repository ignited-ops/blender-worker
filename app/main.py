"""函数计算（FaaS）形态的入口约定：运行时从 app.main 取 app。"""

from app.app import app

__all__ = ["app"]
