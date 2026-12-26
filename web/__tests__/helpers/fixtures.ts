/**
 * 测试数据。结构照着 server 的看板接口真实返回的内容写（GET /api/board/v1/board），
 * 机器信息换成了一台真实的 blender worker 会报上来的样子。
 */
import type { Board, GroupCounts, JobView, WorkerView } from '../../src/api/types';

/** 测试里的“现在”。下面的时间都是照着它写的。 */
export const NOW = '2026-12-26T02:30:00Z';

export const SERVER_URL = 'http://render.example.internal';

const GB = 1024 * 1024 * 1024;

export function makeCounts(overrides: Partial<GroupCounts> = {}): GroupCounts {
    const counts = { queue: 0, running: 0, paused: 0, done: 0, failed: 0, ...overrides };
    const total = overrides.total === undefined ? counts.queue + counts.running + counts.paused + counts.done + counts.failed : overrides.total;
    return { ...counts, total };
}

/** 一个正在渲染的任务。结果和 Flamenco 界面的地址按任务的名字、提交人和编号拼出来，和 server 给的一样。 */
export function makeJob(overrides: Partial<JobView> = {}): JobView {
    const id = overrides.id || '0f3c9a1e-1111-4a2b-9c3d-000000000001';
    const name = overrides.name || '片头_v3';
    const submitter = overrides.submitter === undefined ? 'alice' : overrides.submitter;
    return {
        id,
        name,
        status: 'active',
        group: 'running',
        priority: 50,
        activity: "Changed to status 'active'",
        created: '2026-12-26T01:00:00Z',
        updated: '2026-12-26T02:20:00Z',
        steps_completed: 42,
        steps_total: 250,
        progress: 0.168,
        submitter,
        project: 'demo',
        frames: '1-240',
        results_url: `${SERVER_URL}/w/render-a/_renders/${submitter}/${encodeURIComponent(name)}/`,
        flamenco_url: `${SERVER_URL}/w/render-a/app/jobs/${id}`,
        ...overrides,
    };
}

/** 一台在线、空闲的 blender worker */
export function makeWorker(overrides: Partial<WorkerView> = {}): WorkerView {
    const slug = overrides.slug || 'render-a';
    return {
        slug,
        name: 'Render-A',
        online: true,
        state: 'idle',
        state_text: '空闲',
        message: '',
        first_seen: '2026-12-25T23:10:00Z',
        connected_since: '2026-12-25T23:10:00Z',
        last_seen: '2026-12-25T23:10:00Z',
        remote: '10.20.3.41',
        daemon_version: '0.3.0',
        host: { hostname: 'render-a', os: 'macOS 14.7.8', chip: 'Apple M2 Ultra', memory_bytes: 192 * GB, cpu_count: 24 },
        blender_version: '5.3.1',
        render_device: 'Metal：Apple M2 Ultra',
        flamenco_version: '3.9.3',
        disk_free_bytes: 900 * GB,
        disk_total_bytes: 2048 * GB,
        counts: makeCounts(),
        load: 0,
        jobs: [],
        recent: [],
        fit: '',
        recommended: false,
        urls: {
            submit: `${SERVER_URL}/w/${slug}`,
            addon_zip: `${SERVER_URL}/w/${slug}/flamenco-addon.zip`,
            flamenco: `${SERVER_URL}/_native/${slug}/`,
            renders: `${SERVER_URL}/w/${slug}/_renders/`,
            health: `${SERVER_URL}/w/${slug}/_worker/healthz`,
        },
        ...overrides,
    };
}

/** 一台离线的 blender worker：server 只记得它的名字和最后在线的时间 */
export function makeOfflineWorker(overrides: Partial<WorkerView> = {}): WorkerView {
    return makeWorker({
        online: false,
        state: 'offline',
        state_text: '离线',
        connected_since: null,
        last_seen: '2026-12-26T02:05:00Z',
        host: null,
        blender_version: '',
        render_device: '',
        flamenco_version: '',
        disk_free_bytes: null,
        disk_total_bytes: null,
        counts: null,
        load: null,
        ...overrides,
    });
}

/** 一份还没有任何 blender worker 的看板 */
export function makeBoard(overrides: Partial<Board> = {}): Board {
    return {
        version: '0.3.0',
        server_url: SERVER_URL,
        server_time: NOW,
        instance: 'eae25ac0',
        settling: false,
        workers: [],
        available: 0,
        recommended: null,
        problems: [],
        refused: [],
        ...overrides,
    };
}

/**
 * 一份和真实返回一样完整的看板：一台在渲染（一个任务在渲染、一个在排队、最近结束了两个），
 * 一台空闲，一台离线，另有一台机器因为重名被拒绝加入。
 */
export function sampleBoard(): Board {
    const rendering = makeWorker({
        slug: 'render-a',
        name: 'Render-A',
        state: 'rendering',
        state_text: '渲染中',
        counts: makeCounts({ queue: 1, running: 1, done: 1, failed: 1 }),
        load: 2,
        jobs: [
            makeJob({ id: '0f3c9a1e-1111-4a2b-9c3d-000000000001', name: '片头_v3-20261226-101500', frames: '1-10' }),
            makeJob({
                id: '0f3c9a1e-1111-4a2b-9c3d-000000000002',
                name: 'shot_020',
                status: 'queued',
                group: 'queue',
                priority: 60,
                activity: "Changed to status 'queued'",
                updated: '2026-12-26T01:00:00Z',
                steps_completed: 0,
                steps_total: 120,
                progress: 0,
                submitter: 'bob',
                frames: '1-120',
            }),
        ],
        recent: [
            makeJob({
                id: '0f3c9a1e-1111-4a2b-9c3d-000000000003',
                name: 'shot_010',
                status: 'completed',
                group: 'done',
                activity: "Changed to status 'completed'",
                updated: '2026-12-26T01:10:00Z',
                steps_completed: 96,
                steps_total: 96,
                progress: 1,
                submitter: 'bob',
            }),
            makeJob({
                id: '0f3c9a1e-1111-4a2b-9c3d-000000000004',
                name: 'logo_test',
                status: 'failed',
                group: 'failed',
                activity: "Changed to status 'failed'",
                updated: '2026-12-25T23:40:00Z',
                steps_completed: 3,
                steps_total: 10,
                progress: 0.3,
                results_url: '',
            }),
        ],
    });
    const idle = makeWorker({ slug: 'render-b', name: 'render-b', recommended: true });
    const offline = makeOfflineWorker({ slug: 'render-c', name: 'render-c' });
    return makeBoard({
        workers: [rendering, idle, offline],
        available: 2,
        recommended: { slug: 'render-b', name: 'render-b', reason: '在合适的机器里任务最少（现在没有任务）', submit_url: `${SERVER_URL}/w/render-b` },
        refused: [
            {
                name: 'Render-A',
                slug: 'render-a',
                remote: '10.20.3.57',
                reason: '名字“Render-A”对应的地址 /w/render-a 已经被另一台在线的 blender worker 占用（Render-A，来自 10.20.3.41）。请给这台换一个名字（BW_WORKER_NAME）后重启 daemon',
                at: '2026-12-26T02:27:00Z',
            },
        ],
    });
}
