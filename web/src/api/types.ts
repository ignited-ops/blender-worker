/**
 * server 的看板接口（GET /api/board/v1/board）返回的数据结构。
 * 字段名和接口返回的 JSON 保持一致（下划线命名），不做转换，方便对照 server 的 app/board/service.py。
 * 时间都是 ISO 格式的字符串：server 自己记的是 UTC 时间，任务的创建、更新时间原样来自 Flamenco。
 */

/** 任务按状态分成的五组，也决定用什么颜色 */
export type JobGroup = 'queue' | 'running' | 'paused' | 'done' | 'failed';

/** 一台 blender worker 现在的状态 */
export type WorkerState = 'offline' | 'error' | 'rendering' | 'waiting' | 'idle';

export interface JobView {
    id: string;
    name: string;
    /** Flamenco 的原始状态，例如 active、queued、completed */
    status: string;
    group: JobGroup;
    priority: number;
    activity: string;
    created: string;
    updated: string;
    steps_completed: number;
    steps_total: number;
    /** 0 到 1 */
    progress: number;
    submitter: string;
    project: string;
    frames: string;
    /** 渲染结果的浏览地址；结果不在可以浏览的目录里时为空 */
    results_url: string;
    /** 这个任务在 Flamenco 界面里的地址 */
    flamenco_url: string;
}

export interface GroupCounts {
    queue: number;
    running: number;
    paused: number;
    done: number;
    failed: number;
    total: number;
}

/** blender worker 上的 daemon 报告的机器信息 */
export interface WorkerHost {
    hostname: string;
    os: string;
    chip: string;
    memory_bytes: number | null;
    cpu_count: number | null;
}

export interface WorkerUrls {
    /** 提交地址：填进 Blender 里 Flamenco 插件的 Manager URL */
    submit: string;
    addon_zip: string;
    flamenco: string;
    renders: string;
    health: string;
}

export interface WorkerView {
    /** 地址名：这台的地址是 <server 地址>/w/<slug> */
    slug: string;
    name: string;
    online: boolean;
    state: WorkerState;
    /** 状态的中文说法，由 server 给出：离线、异常、渲染中、排队中、空闲 */
    state_text: string;
    /** 处于“异常”时的原因，其余时候为空 */
    message: string;
    first_seen: string | null;
    connected_since: string | null;
    last_seen: string | null;
    remote: string;
    daemon_version: string;
    /** 离线、或者读不到这台的信息时为 null */
    host: WorkerHost | null;
    /** 这三项不知道时为空 */
    blender_version: string;
    render_device: string;
    flamenco_version: string;
    disk_free_bytes: number | null;
    disk_total_bytes: number | null;
    /** 各组任务的个数；离线、或者读不到这台的任务时为 null */
    counts: GroupCounts | null;
    load: number | null;
    /** 还没结束的任务：先是渲染中的，然后是排队的、暂停的 */
    jobs: JobView[];
    /** 最近结束的任务（完成、失败或取消），最多 5 个 */
    recent: JobView[];
    /** fit 和 recommended 是给提交脚本挑机器用的，看板不显示 */
    fit: '' | 'same' | 'newer' | 'unknown' | 'older';
    recommended: boolean;
    urls: WorkerUrls;
}

/** 现在提交任务用哪一台最合适。给提交脚本用，看板不显示。 */
export interface Recommendation {
    slug: string;
    name: string;
    reason: string;
    submit_url: string;
}

/** 一台想加入、但被 server 拒绝的机器 */
export interface RefusedWorker {
    name: string;
    slug: string;
    /** 它是从哪个地址连过来的 */
    remote: string;
    reason: string;
    at: string | null;
}

export interface Board {
    /** server 的版本 */
    version: string;
    /** 大家访问 server 用的地址，例如 http://render.example.internal */
    server_url: string;
    server_time: string;
    instance: string;
    /** server 刚启动：各台 blender worker 的 daemon 还在重新连上来，这时名单不全是正常的 */
    settling: boolean;
    /** server 已经按名字排好序 */
    workers: WorkerView[];
    /** 现在能接任务的有几台 */
    available: number;
    recommended: Recommendation | null;
    /** server 的配置问题，每条是一句给人看的话 */
    problems: string[];
    refused: RefusedWorker[];
}
