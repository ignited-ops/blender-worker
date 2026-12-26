"""把各台 blender worker 的状态和任务进度汇总成看板的数据。

数据都是现查的：名单来自内存，任务和进度经隧道向每台上的 Flamenco 要，不保存任何东西。
同一份数据给三处用：看板前端、server 自带的状态页、给 agent 用的提交脚本。
"""

from __future__ import annotations

import asyncio
import posixpath
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from app.board.flamenco import TtlCache, WorkerCallError, WorkerClient
from app.core.registry import Worker, WorkerRegistry
from app.tunnel.hub import TunnelHub

# Flamenco 的任务状态 → 看板上的分组
STATUS_GROUPS = {
    "under-construction": "queue",
    "queued": "queue",
    "requeueing": "queue",
    "active": "running",
    "pause-requested": "running",
    "cancel-requested": "running",
    "paused": "paused",
    "completed": "done",
    "failed": "failed",
    "canceled": "failed",
}
GROUPS = ("queue", "running", "paused", "done", "failed")

# 一台 blender worker 的状态，以及给人看的说法
STATE_TEXT = {
    "offline": "离线",
    "error": "异常",
    "rendering": "渲染中",
    "waiting": "排队中",
    "idle": "空闲",
}
# 这些状态下可以接新任务
AVAILABLE_STATES = ("idle", "rendering", "waiting")
# Flamenco Worker 处于这些状态时会领任务
READY_FLAMENCO_WORKER = ("awake", "starting")

JOB_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")

JOBS_TTL = 2.0
INFO_TTL = 15.0
JOBS_TIMEOUT = 8.0
INFO_TIMEOUT = 8.0
RECENT_JOBS = 5

# 工程文件的 Blender 版本和这台装的版本相比：一致最好，其次是这台更新，再次是不知道，最差是这台更旧
FIT_RANK = {"": 0, "same": 0, "newer": 1, "unknown": 2, "older": 3}
FIT_TEXT = {
    "same": "Blender 版本和工程文件一致",
    "newer": "Blender 版本比工程文件新",
    "unknown": "不知道这台的 Blender 版本",
    "older": "Blender 版本比工程文件旧，可能打不开",
}


def iso(timestamp: float | None) -> str | None:
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def major_minor(version: str) -> tuple[int, int] | None:
    match = re.match(r"\s*(\d+)\.(\d+)", version or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def version_fit(have: str, wanted: str) -> str:
    """这台装的 Blender（have）适不适合渲染某个版本（wanted）保存的工程。没有指定 wanted 时返回空串。"""
    want = major_minor(wanted)
    if want is None:
        return ""
    got = major_minor(have)
    if got is None:
        return "unknown"
    if got == want:
        return "same"
    return "newer" if got > want else "older"


def device_text(device: Any) -> str:
    """Cycles 用什么渲染，例如“Metal：Apple M2 Ultra”。"""
    if not isinstance(device, dict):
        return ""
    kind = str(device.get("compute_device_type") or "").upper()
    used = [
        str(d.get("name") or "")
        for d in device.get("devices") or []
        if isinstance(d, dict) and d.get("use") and d.get("type") != "CPU"
    ]
    used = [name for name in used if name]
    if not used or kind in ("", "NONE"):
        return "CPU"
    label = {"METAL": "Metal", "OPTIX": "OptiX", "CUDA": "CUDA", "HIP": "HIP", "ONEAPI": "oneAPI"}.get(kind, kind)
    return f"{label}：{'、'.join(used)}"


def count_groups(groups: Any) -> dict[str, int]:
    counts = {name: 0 for name in GROUPS}
    total = 0
    for group in groups:
        counts[group] = counts.get(group, 0) + 1
        total += 1
    counts["total"] = total
    return counts


def results_path(slug: str, output_path: str, renders_dir: str) -> str:
    """渲染输出目录对应的浏览地址。只有输出在这台 blender worker 的渲染结果目录之内时才有。

    任务里记的输出路径形如 <渲染结果目录>/alice/片头/{timestamp}/######：
    {timestamp} 要到渲染时才换成具体的时间，所以地址只取到它上一级的目录。
    """
    if not output_path or not renders_dir or not output_path.startswith("/"):
        return ""
    root = posixpath.normpath(renders_dir)
    path = posixpath.normpath(output_path)
    if path != root and not path.startswith(root.rstrip("/") + "/"):
        return ""
    parts = [part for part in path[len(root) :].split("/") if part]
    kept: list[str] = []
    for index, part in enumerate(parts):
        if "{" in part or "#" in part:
            break
        if index == len(parts) - 1 and "." in part:
            break  # 最后一段带扩展名：是文件名，不是目录
        kept.append(part)
    return f"/w/{slug}/_renders/" + "".join(quote(part) + "/" for part in kept)


def job_view(slug: str, server_url: str, job: dict[str, Any], renders_dir: str = "") -> dict[str, Any]:
    status = str(job.get("status") or "")
    total = int(job.get("steps_total") or 0)
    done = int(job.get("steps_completed") or 0)
    if status == "completed":
        progress = 1.0
    elif total > 0:
        progress = max(0.0, min(1.0, done / total))
    else:
        progress = 0.0
    settings = job.get("settings") or {}
    metadata = job.get("metadata") or {}
    results = results_path(slug, str(settings.get("render_output_path") or ""), renders_dir)
    job_id = str(job.get("id") or "")
    return {
        "id": job_id,
        "name": str(job.get("name") or ""),
        "status": status,
        "group": STATUS_GROUPS.get(status, "queue"),
        "priority": job.get("priority", 0),
        "activity": str(job.get("activity") or ""),
        "created": str(job.get("created") or ""),
        "updated": str(job.get("updated") or ""),
        "steps_completed": done,
        "steps_total": total,
        "progress": round(progress, 4),
        "submitter": str(metadata.get("user.name") or ""),
        "project": str(metadata.get("project") or ""),
        "frames": str(settings.get("frames") or ""),
        "results_url": server_url + results if results else "",
        "flamenco_url": f"{server_url}/w/{slug}/app/jobs/{job_id}",
    }


def recommend(views: list[dict[str, Any]]) -> dict[str, Any] | None:
    """现在提交任务，用哪一台最合适：能接任务的里面，先看 Blender 版本合不合适，再看谁手上的任务最少。"""
    candidates = [view for view in views if view["state"] in AVAILABLE_STATES]
    if not candidates:
        return None

    def rank(view: dict[str, Any]) -> int:
        return FIT_RANK.get(view["fit"], 2)

    best = min(candidates, key=lambda v: (rank(v), v["load"] or 0, v["name"].lower(), v["slug"]))
    load = best["load"] or 0
    busy = "现在没有任务" if load == 0 else f"现在有 {load} 个任务在排队或渲染"
    peers = [view for view in candidates if rank(view) == rank(best)]
    fit = FIT_TEXT.get(best["fit"], "")
    if len(candidates) == 1:
        reason = f"现在只有这一台能接任务（{busy}）"
    elif len(peers) == 1:
        # 靠 Blender 版本就分出了高下
        return {
            "slug": best["slug"],
            "name": best["name"],
            "reason": f"{fit}，比其他几台更合适（{busy}）",
            "submit_url": best["urls"]["submit"],
        }
    elif all((view["load"] or 0) == load for view in peers):
        reason = f"和其他合适的机器任务一样多（{busy}），按名字取了第一台"
    else:
        reason = f"在合适的机器里任务最少（{busy}）"
    if fit:
        reason = f"{fit}；{reason}"
    return {"slug": best["slug"], "name": best["name"], "reason": reason, "submit_url": best["urls"]["submit"]}


class BoardService:
    def __init__(self, registry: WorkerRegistry, hub: TunnelHub, client: WorkerClient, version: str = ""):
        self.registry = registry
        self.hub = hub
        self.client = client
        self.version = version
        self.cache = TtlCache()

    async def _info(self, slug: str) -> dict[str, Any]:
        """daemon 报告的本机信息：Blender、渲染设备、磁盘、Flamenco 是否在运行。"""
        key = f"info:{slug}"
        data = await self.cache.get(
            key,
            INFO_TTL,
            lambda: self.client.get_json(slug, "/_worker/info", target="local", timeout=INFO_TIMEOUT),
        )
        if not isinstance(data, dict):
            return {}
        if "slow" in (data.get("pending") or []):
            # daemon 刚启动时，Blender 版本、渲染设备这些慢的检查还在后台做：这份半成品不留着，下次再问
            self.cache.drop(key)
        return data

    def touched(self, slug: str) -> None:
        """这台上的任务刚刚被改动过（例如提交了新任务）：下次看板要重新查，不用几秒前的结果。"""
        self.cache.drop(f"jobs:{slug}")

    async def _jobs(self, slug: str) -> list[dict[str, Any]]:
        async def load() -> list[dict[str, Any]]:
            data = await self.client.get_json(slug, "/api/v3/jobs", timeout=JOBS_TIMEOUT)
            jobs = data.get("jobs") if isinstance(data, dict) else None
            return [job for job in jobs if isinstance(job, dict)] if isinstance(jobs, list) else []

        return await self.cache.get(f"jobs:{slug}", JOBS_TTL, load)

    def _base_view(self, worker: Worker, server_url: str) -> dict[str, Any]:
        base = f"{server_url}/w/{worker.slug}"
        online = self.hub.online(worker.slug)
        return {
            "slug": worker.slug,
            "name": worker.name,
            "online": online,
            "state": "offline",
            "state_text": STATE_TEXT["offline"],
            "message": "",
            "first_seen": iso(worker.first_seen),
            "connected_since": iso(worker.online_since) if online else None,
            "last_seen": iso(worker.last_seen),
            "remote": worker.remote,
            "daemon_version": worker.version,
            "host": None,
            "blender_version": "",
            "render_device": "",
            "flamenco_version": "",
            "disk_free_bytes": None,
            "disk_total_bytes": None,
            "counts": None,
            "load": None,
            "jobs": [],
            "recent": [],
            "fit": "",
            "recommended": False,
            "urls": {
                "submit": base,
                "addon_zip": base + "/flamenco-addon.zip",
                "flamenco": f"{server_url}/_native/{worker.slug}/",
                "renders": base + "/_renders/",
                "health": base + "/_worker/healthz",
            },
        }

    async def worker_view(self, worker: Worker, server_url: str, blender: str = "") -> dict[str, Any]:
        view = self._base_view(worker, server_url)
        if not view["online"]:
            return view
        info, jobs = await asyncio.gather(self._info(worker.slug), self._jobs(worker.slug), return_exceptions=True)
        for outcome in (info, jobs):
            if isinstance(outcome, BaseException) and not isinstance(outcome, WorkerCallError):
                raise outcome

        problem = ""
        renders_dir = ""
        if isinstance(info, dict):
            host = info.get("host") or {}
            view["host"] = {
                "hostname": str(host.get("hostname") or ""),
                "os": str(host.get("os") or ""),
                "chip": str(host.get("chip") or ""),
                "memory_bytes": host.get("memory_bytes"),
                "cpu_count": host.get("cpu_count"),
            }
            view["blender_version"] = str((info.get("blender") or {}).get("version") or "")
            view["render_device"] = device_text(info.get("render_device"))
            flamenco = info.get("flamenco") or {}
            view["flamenco_version"] = str(flamenco.get("version") or "")
            storage = info.get("storage") or {}
            renders_dir = str(storage.get("renders_dir") or "")
            view["disk_free_bytes"] = storage.get("free_bytes")
            view["disk_total_bytes"] = storage.get("total_bytes")
            if not flamenco.get("up"):
                problem = "这台上的 Flamenco Manager 没有响应，提交不了任务"
            else:
                flamenco_workers = flamenco.get("workers")
                ready = [w for w in flamenco_workers or [] if w.get("status") in READY_FLAMENCO_WORKER]
                if isinstance(flamenco_workers, list) and not ready:
                    if any(w.get("status") == "error" for w in flamenco_workers):
                        problem = (
                            "这台上的 Flamenco Worker 被标成了 error，暂时不领任务。"
                            "daemon 会自动请求唤醒，一般一两分钟内恢复；一直不恢复就到那台机器上查看 Flamenco Worker 的日志"
                        )
                    else:
                        problem = "这台上没有在线的 Flamenco Worker，任务提交后不会开始渲染"
        view["fit"] = version_fit(view["blender_version"], blender)

        if isinstance(jobs, WorkerCallError):
            problem = problem or jobs.message
        else:
            views = [job_view(worker.slug, server_url, job, renders_dir) for job in jobs]
            view["counts"] = count_groups(item["group"] for item in views)
            view["load"] = view["counts"]["queue"] + view["counts"]["running"]
            running = sorted((j for j in views if j["group"] == "running"), key=lambda j: j["created"])
            queued = sorted(
                (j for j in views if j["group"] == "queue"), key=lambda j: (-int(j["priority"] or 0), j["created"])
            )
            paused = sorted((j for j in views if j["group"] == "paused"), key=lambda j: j["created"])
            view["jobs"] = [*running, *queued, *paused]
            finished = [j for j in views if j["group"] in ("done", "failed")]
            finished.sort(key=lambda j: j["updated"] or j["created"], reverse=True)
            view["recent"] = finished[:RECENT_JOBS]
        if isinstance(info, WorkerCallError) and not problem and view["counts"] is None:
            problem = info.message

        if problem:
            view["state"] = "error"
            view["message"] = problem
        elif view["counts"]["running"]:
            view["state"] = "rendering"
        elif view["counts"]["queue"]:
            view["state"] = "waiting"
        else:
            view["state"] = "idle"
        view["state_text"] = STATE_TEXT[view["state"]]
        return view

    async def job(self, slug: str, job_id: str, server_url: str) -> dict[str, Any]:
        """一个任务现在的状态和进度。提交脚本靠它查进度、找渲染结果在哪里。"""
        worker = self.registry.get(slug)
        if worker is None:
            raise WorkerCallError("unknown_worker", f"没有叫 {slug} 的 blender worker", 404)
        if not JOB_ID_RE.match(job_id):
            raise WorkerCallError("unknown_job", "任务编号的格式不对", 404)
        status, data = await self.client.call(slug, "GET", f"/api/v3/jobs/{job_id}", timeout=JOBS_TIMEOUT)
        if status == 404:
            raise WorkerCallError("unknown_job", f"{worker.name} 上没有编号为 {job_id} 的任务", 404)
        if status != 200 or not isinstance(data, dict):
            raise WorkerCallError("bad_response", f"blender worker {slug} 返回了意外的结果（HTTP {status}）", 502)
        renders_dir = ""
        try:
            renders_dir = str(((await self._info(slug)).get("storage") or {}).get("renders_dir") or "")
        except WorkerCallError:
            pass  # 读不到渲染结果目录时只是没有结果地址，进度照常返回
        return {
            "worker": {"slug": worker.slug, "name": worker.name},
            "job": job_view(slug, server_url, data, renders_dir),
        }

    async def snapshot(self, server_url: str, blender: str = "", problems: list[str] | None = None) -> dict[str, Any]:
        """看板的全部数据。blender 是要提交的工程文件的 Blender 版本（可以不给），只影响推荐哪一台。"""
        workers = self.registry.workers()
        views = list(await asyncio.gather(*(self.worker_view(w, server_url, blender) for w in workers)))
        choice = recommend(views)
        for view in views:
            view["recommended"] = choice is not None and view["slug"] == choice["slug"]
        refused = [{**item, "at": iso(item["at"])} for item in self.registry.refused()]
        return {
            "version": self.version,
            "server_url": server_url,
            "server_time": iso(datetime.now(tz=timezone.utc).timestamp()),
            "instance": self.hub.instance_id,
            "settling": self.registry.settling,
            "workers": views,
            "available": sum(1 for view in views if view["state"] in AVAILABLE_STATES),
            "recommended": choice,
            "problems": [*self.registry.problems, *(problems or [])],
            "refused": refused,
        }
