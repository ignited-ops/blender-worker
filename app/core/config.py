"""服务端配置：全部来自环境变量（BW_ 前缀），本地开发时也会读当前目录的 .env。

必填的只有两项：BW_ALLOW（谁可以访问）和 BW_TOKEN（blender worker 加入用的口令）。
"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BW_", env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = Field("local", description="运行环境，仅用于展示和日志")

    # ---- 谁可以访问 ----
    allow: str = Field("", description="允许访问的网段，逗号或空格分隔，例如 10.0.0.0/8, 192.168.0.0/16")
    trust_forwarded_for: int = Field(
        0, ge=0, le=5, description="server 前面有几层可信的反向代理；0 表示不看 X-Forwarded-For"
    )

    # ---- blender worker 怎么加入 ----
    token: str = Field("", description="加入口令：各台 blender worker 的 daemon 带着它连上来，就会自动出现在看板上")
    offline_keep_hours: float = Field(24.0, ge=0, description="一台 blender worker 离线多久之后从名单里去掉")
    settle_seconds: float = Field(
        60.0, ge=0, description="server 启动后的这段时间里，请求会稍等一下还没有重新连上来的 blender worker"
    )

    # ---- 转发 ----
    public_url: str = Field("", description="agent worker 访问本服务用的地址，用于生成各种说明里的地址")
    tunnel_wait_seconds: float = Field(5.0, ge=0, le=60, description="暂时没有可用连接时最多等多久")
    upstream_read_timeout_seconds: float = Field(300.0, gt=0, description="等 blender worker 返回数据的最长时间")

    # ---- 看板 ----
    board_origins: str = Field("", description="单独部署的看板前端的地址，逗号分隔；只有它们可以跨域读取看板数据")
