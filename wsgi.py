"""公司 PaaS 的入口约定：gunicorn 加载这里的 application。"""

from app.app import app

application = app
