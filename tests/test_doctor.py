"""自检脚本 doctor.sh 的 server 和 agent-worker 两个角色（blender-worker 角色要真的装成常驻服务才能查）。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import ROOT, Stack, fake_blender, wait_until
from tests.test_skill_render import board_knows_blender, script_env

DOCTOR = ROOT / "scripts" / "doctor.sh"


async def doctor(*args: str, env: dict[str, str]) -> tuple[int, str]:
    process = await asyncio.create_subprocess_exec(
        "/bin/bash",
        str(DOCTOR),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    out, _ = await asyncio.wait_for(process.communicate(), 120)
    return process.returncode or 0, out.decode("utf-8")


async def test_server_role(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b")).start(daemon=False)
    run_env = script_env(tmp_path)
    try:
        # 还没有 blender worker
        code, out = await doctor("server", env.server.url, env=run_env)
        assert code == 1, out
        assert f"通过  server 在运行：{env.server.url}" in out
        assert "失败  还没有 blender worker 连上来" in out and "口令填 server 的 BW_TOKEN" in out
        assert "通过  看板数据读得到，server 版本 0.3.0" in out
        assert "有 1 项失败" in out

        await env.start_daemon("render-a", name="Render A")
        await env.start_daemon("render-b")
        code, out = await doctor("server", env.server.url + "/", env=run_env)
        assert code == 0, out
        assert "通过  render-a（Render A）在线" in out and "通过  render-b（render-b）在线" in out
        assert f"网页：{env.server.url}/_relay/" in out and "全部通过。" in out

        # 一台离线：提醒，但不算失败
        await env.workers["render-b"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-b"))
        code, out = await doctor("server", env.server.url, env=run_env)
        assert code == 0, out
        assert "注意  render-b（render-b）离线" in out and "全部通过，1 项需要注意。" in out

        # 全都离线：提交不了任务
        await env.workers["render-a"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-a"))
        code, out = await doctor("server", env.server.url, env=run_env)
        assert code == 1 and "失败  没有一台 blender worker 在线，现在提交不了任务" in out
    finally:
        await env.stop()

    # server 没有在运行
    code, out = await doctor("server", env.server.url, env=run_env)
    assert code == 1 and "失败  server 没有响应" in out


async def test_server_role_reports_configuration_problems(tmp_path: Path) -> None:
    env = await Stack(tmp_path, token="short").start(daemon=False)
    try:
        code, out = await doctor("server", env.server.url, env=script_env(tmp_path))
        assert code == 1
        assert "失败  server 的配置有问题：" in out and "BW_TOKEN" in out
    finally:
        await env.stop()

    env = await Stack(tmp_path, allow="10.0.0.0/8").start(daemon=False)
    try:
        # 自检在 server 本机上运行时，即使本机不在放行网段里也能看到状态
        code, out = await doctor("server", env.server.url, env=script_env(tmp_path))
        assert "失败  还没有 blender worker 连上来" in out
        assert "注意  这台机器不在 BW_ALLOW 放行的网段里，看不了看板" in out
    finally:
        await env.stop()


async def test_agent_worker_role(tmp_path: Path) -> None:
    env = await Stack(tmp_path, workers=("render-a", "render-b", "render-c")).start(daemon=False)
    try:
        await env.start_daemon("render-a", blender=fake_blender(tmp_path / "bin", "5.3.1"))
        await env.start_daemon("render-b", blender=fake_blender(tmp_path / "bin", "4.2.3"))
        await env.start_daemon("render-c")
        await env.workers["render-c"].stop_daemon()
        await wait_until(lambda: not env.hub.online("render-c"))
        await board_knows_blender(env)
        mine = fake_blender(tmp_path / "mine", "5.3.0")
        run_env = script_env(tmp_path, BLENDER_BIN=mine)

        code, out = await doctor("agent-worker", env.server.url, env=run_env)
        assert code == 1, out  # 有一台没连上
        assert f"通过  访问得到 server：{env.server.url}" in out
        assert f"通过  Blender 5.3：{mine}" in out
        assert "通过  render-a（render-a）在线，整条链路是通的，Flamenco 版本 3.9.3" in out
        assert f"通过  render-a 的渲染结果页面打得开：{env.server.url}/w/render-a/_renders/" in out
        assert "通过  render-a 的 Blender 主次版本和本机一致（5.3）" in out
        assert "注意  render-b 的 Blender 是 4.2，本机是 5.3" in out
        assert "失败  render-c（render-c）没有连上 server" in out
        assert f"任务进度和各台的状态：{env.server.url}/_relay/" in out
        assert f"curl -fsSL {env.server.url}/_dl/install-skill.sh | bash" in out

        # 只查一台
        code, out = await doctor("agent-worker", f"{env.server.url}/w/render-a", env=run_env)
        assert code == 0, out
        assert "render-b" not in out and "render-c" not in out and "全部通过。" in out

        # 只查版本不一致的那台：这台不适合渲染本机的工程
        code, out = await doctor("agent-worker", f"{env.server.url}/w/render-b/", env=run_env)
        assert code == 1
        assert "失败  没有一台在线的 blender worker 和本机的 Blender 5.3 主次版本一致" in out

        code, out = await doctor("agent-worker", f"{env.server.url}/w/render-z", env=run_env)
        assert code == 1 and "失败  server 上没有叫 render-z 的 blender worker" in out
        assert "现在有： render-a render-b render-c" in out

        # 本机没有 Blender：只提醒，各台的版本列出来供参考
        code, out = await doctor(
            "agent-worker", f"{env.server.url}/w/render-a", env={**run_env, "BLENDER_BIN": "/nonexistent/blender"}
        )
        assert code == 0, out
        assert "注意  没有找到本机的 Blender" in out and "render-a 用的是 Blender 5.3" in out
    finally:
        await env.stop()


async def test_agent_worker_role_explains_network_problems(tmp_path: Path) -> None:
    run_env = script_env(tmp_path)
    code, out = await doctor("agent-worker", "http://127.0.0.1:9", env=run_env)
    assert code == 1 and "失败  连不上 server：http://127.0.0.1:9" in out and "内网或 VPN" in out

    env = await Stack(tmp_path, allow="10.0.0.0/8").start()
    try:
        code, out = await doctor("agent-worker", env.server.url, env=run_env)
        assert code == 1
        assert "失败  server 不放行这台机器所在的网段，访问不了 default" in out and "BW_ALLOW" in out
        assert "稍等几秒再试" not in out
    finally:
        await env.stop()

    env = await Stack(tmp_path).start(daemon=False)
    try:
        code, out = await doctor("agent-worker", env.server.url, env=run_env)
        assert code == 1 and "失败  还没有 blender worker 连上 server" in out
    finally:
        await env.stop()

    code, out = await doctor(env=run_env)
    assert code == 2 and "doctor.sh agent-worker <地址>" in out
    code, out = await doctor("agent-worker", env=run_env)
    assert code == 2
