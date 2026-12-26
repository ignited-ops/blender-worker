/**
 * 看板页面上的内容：汇总、每台 blender worker 的卡片和任务、要留意的事、复制、如何接入。
 */
import { screen, within } from '@testing-library/react';
import {
    advance,
    card,
    copyable,
    endBoardTest,
    facts,
    header,
    installClipboard,
    linkName,
    openWith,
    setupUser,
    SKILL_COMMAND,
    startBoardTest,
    WORKER_COMMAND,
} from '../helpers/boardPage';
import type { FakeServer } from '../helpers/fakeServer';
import { makeBoard, makeCounts, makeJob, makeOfflineWorker, makeWorker, NOW, sampleBoard, SERVER_URL } from '../helpers/fixtures';

let server: FakeServer;

beforeEach(() => {
    server = startBoardTest();
});

afterEach(endBoardTest);

describe('汇总', () => {
    it('写着有几台、几台在线，几个任务在渲染、几个在排队', async () => {
        await openWith(server, sampleBoard());

        expect(screen.getByText('3 台 blender worker，2 台在线；1 个任务渲染中，1 个排队中。')).toBeInTheDocument();
    });

    it('每台 blender worker 一张卡片，顺序和 server 给的一样', async () => {
        await openWith(server, sampleBoard());

        expect(screen.getAllByRole('article').map((item) => within(item).getByRole('heading', { level: 2 }).textContent)).toEqual([
            'Render-A',
            'render-b',
            'render-c',
        ]);
    });
});

describe('正在渲染的 blender worker', () => {
    it('写着名字、地址名和状态', async () => {
        await openWith(server, sampleBoard());

        expect(within(header('Render-A')).getByRole('heading', { level: 2, name: 'Render-A' })).toBeInTheDocument();
        expect(within(header('Render-A')).getByText('render-a')).toBeInTheDocument();
        expect(within(header('Render-A')).getByText('渲染中')).toHaveClass('badge', 'badge_running');
    });

    it('列出这台机器的情况', async () => {
        await openWith(server, sampleBoard());

        expect(facts('Render-A')).toEqual({
            Blender: '5.3.1',
            渲染设备: 'Metal：Apple M2 Ultra',
            主机: 'Apple M2 Ultra · 192 GB 内存',
            磁盘: '剩余 900 GB / 共 2.0 TB',
            '连上 server': '3 小时前',
        });
    });

    it('给出提交地址，以及去 Flamenco 界面和渲染结果的链接', async () => {
        await openWith(server, sampleBoard());
        const a = within(card('Render-A'));

        expect(a.getByText(`${SERVER_URL}/w/render-a`)).toBeInTheDocument();
        const flamenco = a.getByRole('link', { name: linkName('Render-A 的', 'Flamenco 界面') });
        expect(flamenco).toHaveAttribute('href', `${SERVER_URL}/_native/render-a/`);
        expect(flamenco).toHaveAttribute('target', '_blank');
        expect(flamenco).toHaveAttribute('rel', 'noopener noreferrer');
        expect(a.getByRole('link', { name: linkName('Render-A 的', '渲染结果') })).toHaveAttribute('href', `${SERVER_URL}/w/render-a/_renders/`);
    });

    it('当前任务：名字点开是 Flamenco 里的任务，带中文的状态、提交人和帧', async () => {
        await openWith(server, sampleBoard());
        const rows = within(within(card('Render-A')).getByRole('region', { name: '当前任务' })).getAllByRole('listitem');

        expect(rows).toHaveLength(2);
        expect(within(rows[0]).getByRole('link', { name: linkName('片头_v3-20261226-101500') })).toHaveAttribute(
            'href',
            `${SERVER_URL}/w/render-a/app/jobs/0f3c9a1e-1111-4a2b-9c3d-000000000001`,
        );
        expect(within(rows[0]).getByText('渲染中')).toHaveClass('badge_running');
        expect(within(rows[0]).getByText('提交人：alice')).toBeInTheDocument();
        expect(within(rows[0]).getByText('帧：1-10')).toBeInTheDocument();

        expect(within(rows[1]).getByRole('link', { name: linkName('shot_020') })).toHaveAttribute(
            'href',
            `${SERVER_URL}/w/render-a/app/jobs/0f3c9a1e-1111-4a2b-9c3d-000000000002`,
        );
        expect(within(rows[1]).getByText('排队中')).toHaveClass('badge_queue');
        expect(within(rows[1]).getByText('提交人：bob')).toBeInTheDocument();
        expect(within(rows[1]).getByText('帧：1-120')).toBeInTheDocument();
    });

    it('当前任务：进度条的数值、百分比和步数都对', async () => {
        await openWith(server, sampleBoard());
        const a = within(card('Render-A'));

        const running = a.getByRole('progressbar', { name: '片头_v3-20261226-101500 的进度' });
        expect(running).toHaveAttribute('aria-valuemin', '0');
        expect(running).toHaveAttribute('aria-valuemax', '100');
        expect(running).toHaveAttribute('aria-valuenow', '17');
        expect(running).toHaveAttribute('aria-valuetext', '17%，42 / 250 步');
        expect(running.firstElementChild).toHaveStyle({ width: '17%' });
        expect(a.getByText('17%')).toBeInTheDocument();
        expect(a.getByText('42 / 250 步')).toBeInTheDocument();

        const queued = a.getByRole('progressbar', { name: 'shot_020 的进度' });
        expect(queued).toHaveAttribute('aria-valuenow', '0');
        expect(queued).toHaveAttribute('aria-valuetext', '0%，0 / 120 步');
        expect(queued.firstElementChild).toHaveStyle({ width: '0%' });
        expect(a.getByText('0%')).toBeInTheDocument();
        expect(a.getByText('0 / 120 步')).toBeInTheDocument();

        expect(a.getAllByRole('progressbar')).toHaveLength(2);
    });

    it('最近结束：结果怎么样、什么时候结束的，有结果就给链接', async () => {
        await openWith(server, sampleBoard());
        const rows = within(within(card('Render-A')).getByRole('region', { name: '最近结束' })).getAllByRole('listitem');

        expect(rows).toHaveLength(2);
        expect(within(rows[0]).getByRole('link', { name: linkName('shot_010') })).toHaveAttribute(
            'href',
            `${SERVER_URL}/w/render-a/app/jobs/0f3c9a1e-1111-4a2b-9c3d-000000000003`,
        );
        expect(within(rows[0]).getByText('已完成')).toHaveClass('badge_done');
        expect(within(rows[0]).getByText('1 小时前')).toHaveAttribute('datetime', '2026-12-26T01:10:00Z');
        expect(within(rows[0]).getByRole('link', { name: linkName('shot_010 的', '结果') })).toHaveAttribute(
            'href',
            `${SERVER_URL}/w/render-a/_renders/bob/shot_010/`,
        );

        expect(within(rows[1]).getByRole('link', { name: linkName('logo_test') })).toBeInTheDocument();
        expect(within(rows[1]).getByText('失败')).toHaveClass('badge_failed');
        expect(within(rows[1]).getByText('2 小时前')).toBeInTheDocument();
        expect(within(rows[1]).queryByRole('link', { name: /结果/ })).not.toBeInTheDocument();
        expect(within(rows[1]).queryByRole('progressbar')).not.toBeInTheDocument();
    });

    it('取消掉的任务写“已取消”', async () => {
        const canceled = makeJob({ id: 'job-9', name: 'old_cut', status: 'canceled', group: 'failed', progress: 0.5, updated: '2026-12-26T02:10:00Z' });
        await openWith(server, makeBoard({ workers: [makeWorker({ counts: makeCounts({ failed: 1 }), recent: [canceled] })] }));

        const rows = within(within(card('Render-A')).getByRole('region', { name: '最近结束' })).getAllByRole('listitem');
        expect(within(rows[0]).getByText('已取消')).toHaveClass('badge_failed');
        expect(within(rows[0]).getByText('20 分钟前')).toBeInTheDocument();
        expect(within(card('Render-A')).queryByRole('region', { name: '当前任务' })).not.toBeInTheDocument();
    });

    it.each([
        ['under-construction', 'queue', '准备中'],
        ['requeueing', 'queue', '重新排队'],
        ['pause-requested', 'running', '正在暂停'],
        ['paused', 'paused', '已暂停'],
        ['cancel-requested', 'running', '正在取消'],
    ] as const)('当前任务的状态 %s 写成中文', async (status, group, label) => {
        const job = makeJob({ status, group });
        await openWith(server, makeBoard({ workers: [makeWorker({ counts: makeCounts({ [group]: 1 }), jobs: [job] })] }));

        const rows = within(within(card('Render-A')).getByRole('region', { name: '当前任务' })).getAllByRole('listitem');
        expect(within(rows[0]).getByText(label)).toHaveClass(`badge_${group}`);
    });

    it('任务很多时先显示前 6 个，其余的点开才看得到', async () => {
        const jobs = [1, 2, 3, 4, 5, 6, 7, 8].map((n) =>
            makeJob({ id: `job-${n}`, name: `shot_${n}`, status: n === 1 ? 'active' : 'queued', group: n === 1 ? 'running' : 'queue' }),
        );
        const worker = makeWorker({ state: 'rendering', state_text: '渲染中', counts: makeCounts({ running: 1, queue: 7 }), jobs });
        await openWith(server, makeBoard({ workers: [worker] }));
        const user = setupUser();
        const active = within(card('Render-A')).getByRole('region', { name: '当前任务' });

        expect(within(active).getAllByRole('progressbar')).toHaveLength(8);
        expect(within(active).getByRole('progressbar', { name: 'shot_6 的进度' })).toBeVisible();
        expect(within(active).getByRole('progressbar', { name: 'shot_7 的进度' })).not.toBeVisible();
        expect(within(active).getByRole('progressbar', { name: 'shot_8 的进度' })).not.toBeVisible();

        await user.click(within(active).getByText('另有 2 个任务'));

        expect(within(active).getByRole('progressbar', { name: 'shot_7 的进度' })).toBeVisible();
        expect(within(active).getByRole('progressbar', { name: 'shot_8 的进度' })).toBeVisible();
    });

    it('任务的地址不是 http(s) 时，名字不做成链接', async () => {
        const job = makeJob({ name: 'odd_job', flamenco_url: 'javascript:alert(1)', results_url: 'javascript:alert(2)' });
        const done = makeJob({ id: 'job-2', name: 'odd_done', status: 'completed', group: 'done', flamenco_url: '', results_url: 'javascript:alert(3)' });
        await openWith(server, makeBoard({ workers: [makeWorker({ counts: makeCounts({ running: 1, done: 1 }), jobs: [job], recent: [done] })] }));
        const a = within(card('Render-A'));

        expect(a.getByText('odd_job')).toBeInTheDocument();
        expect(a.getByText('odd_done')).toBeInTheDocument();
        // 卡片里只剩去这台机器的那两个链接
        expect(a.getAllByRole('link').map((link) => link.getAttribute('href'))).toEqual([
            `${SERVER_URL}/_native/render-a/`,
            `${SERVER_URL}/w/render-a/_renders/`,
        ]);
        expect(document.querySelector('a[href^="javascript"]')).toBeNull();
    });

    it('没有提交人和帧的任务不留空的说明', async () => {
        const job = makeJob({ submitter: '', frames: '' });
        await openWith(server, makeBoard({ workers: [makeWorker({ counts: makeCounts({ running: 1 }), jobs: [job] })] }));

        expect(within(card('Render-A')).queryByText(/提交人/)).not.toBeInTheDocument();
        expect(within(card('Render-A')).queryByText(/^帧/)).not.toBeInTheDocument();
    });
});

describe('看的人电脑上的时间不准', () => {
    it('“多久以前”照样按 server 的时间算', async () => {
        // 这台电脑的钟快了一个小时
        jest.setSystemTime(Date.parse(NOW) + 3600 * 1000);

        await openWith(server, sampleBoard());

        expect(facts('Render-A')['连上 server']).toBe('3 小时前');
        expect(within(card('render-c')).getByText('离线，最后在线：')).toHaveTextContent(/^离线，最后在线：25 分钟前$/);
        expect(within(screen.getByRole('region', { name: '需要留意' })).getByText('3 分钟前')).toBeInTheDocument();
        expect(within(card('Render-A')).getByText('1 小时前')).toHaveAttribute('datetime', '2026-12-26T01:10:00Z');
        // 页面自己记的“什么时候更新的”不受影响
        expect(screen.getByText('刚刚').parentElement).toHaveTextContent(/^刚刚更新$/);
    });
});

describe('空闲的 blender worker', () => {
    it('写“没有任务”，状态是“空闲”', async () => {
        await openWith(server, sampleBoard());
        const b = within(card('render-b'));

        expect(within(header('render-b')).getByText('空闲')).toHaveClass('badge_done');
        expect(b.getByText('没有任务')).toBeInTheDocument();
        expect(b.queryByRole('region', { name: '当前任务' })).not.toBeInTheDocument();
        expect(b.queryByRole('region', { name: '最近结束' })).not.toBeInTheDocument();
        expect(b.queryByRole('progressbar')).not.toBeInTheDocument();
    });

    it('名字和地址名一样时不重复写', async () => {
        await openWith(server, sampleBoard());

        expect(within(header('render-b')).getAllByText('render-b')).toHaveLength(1);
        expect(within(header('render-b')).queryByText('地址名：')).not.toBeInTheDocument();
    });

    it('只有排队的任务时状态是“排队中”', async () => {
        const worker = makeWorker({
            state: 'waiting',
            state_text: '排队中',
            counts: makeCounts({ queue: 1 }),
            jobs: [makeJob({ status: 'queued', group: 'queue', progress: 0, steps_completed: 0, steps_total: 0 })],
        });
        await openWith(server, makeBoard({ workers: [worker] }));

        expect(within(header('Render-A')).getByText('排队中')).toHaveClass('badge_queue');
        const bar = within(card('Render-A')).getByRole('progressbar', { name: '片头_v3 的进度' });
        expect(bar).toHaveAttribute('aria-valuenow', '0');
        expect(bar).toHaveAttribute('aria-valuetext', '0%');
        expect(within(card('Render-A')).queryByText(/步$/)).not.toBeInTheDocument();
    });

    it('没检测出来的项目不列', async () => {
        const worker = makeWorker({ blender_version: '', render_device: '', disk_free_bytes: null, disk_total_bytes: null });
        await openWith(server, makeBoard({ workers: [worker] }));

        expect(facts('Render-A')).toEqual({ 主机: 'Apple M2 Ultra · 192 GB 内存', '连上 server': '3 小时前' });
    });
});

describe('离线的 blender worker', () => {
    it('写着“离线”和最后在线的时间，不写任何任务的内容', async () => {
        await openWith(server, sampleBoard());
        const c = within(card('render-c'));

        expect(within(header('render-c')).getByText('离线')).toHaveClass('badge_neutral', 'badge_plain');
        expect(c.getByText('离线，最后在线：')).toHaveTextContent(/^离线，最后在线：25 分钟前$/);
        expect(c.getByText('25 分钟前')).toHaveAttribute('datetime', '2026-12-26T02:05:00Z');
        expect(c.queryByText('没有任务')).not.toBeInTheDocument();
        expect(c.queryByRole('region')).not.toBeInTheDocument();
        expect(c.queryByRole('progressbar')).not.toBeInTheDocument();
    });

    it('不列机器的情况，不给打不开的链接，提交地址还在', async () => {
        await openWith(server, sampleBoard());
        const c = within(card('render-c'));

        expect(facts('render-c')).toEqual({});
        expect(card('render-c').querySelector('dl')).toBeNull();
        expect(c.queryByRole('link')).not.toBeInTheDocument();
        expect(c.getByText(`${SERVER_URL}/w/render-c`)).toBeInTheDocument();
    });

    it('离线前留下的任务也不显示', async () => {
        const worker = makeOfflineWorker({ jobs: [makeJob()], recent: [makeJob({ id: 'job-2', status: 'completed', group: 'done' })] });
        await openWith(server, makeBoard({ workers: [worker] }));

        expect(within(card('Render-A')).queryByRole('progressbar')).not.toBeInTheDocument();
        expect(within(card('Render-A')).queryByText('片头_v3')).not.toBeInTheDocument();
    });

    it('不知道最后在线的时间时只写“离线”', async () => {
        await openWith(server, makeBoard({ workers: [makeOfflineWorker({ last_seen: null })] }));

        const texts = within(card('Render-A')).getAllByText('离线');
        expect(texts).toHaveLength(2);
        expect(texts[1].tagName).toBe('P');
        expect(within(card('Render-A')).queryByText(/最后在线/)).not.toBeInTheDocument();
    });
});

describe('异常的 blender worker', () => {
    const message = '这台上没有在线的 Flamenco Worker，任务提交后不会开始渲染';

    it('写着“异常”和原因；读得到的任务照常显示', async () => {
        const worker = makeWorker({
            state: 'error',
            state_text: '异常',
            message,
            counts: makeCounts({ queue: 1 }),
            jobs: [makeJob({ name: 'shot_030', status: 'queued', group: 'queue', progress: 0, steps_completed: 0, steps_total: 80 })],
        });
        await openWith(server, makeBoard({ workers: [worker] }));
        const a = within(card('Render-A'));

        expect(within(header('Render-A')).getByText('异常')).toHaveClass('badge_failed');
        expect(a.getByRole('alert')).toHaveTextContent(message);
        expect(a.getByRole('alert')).toHaveTextContent(/^Render-A：/);
        expect(a.getByRole('progressbar', { name: 'shot_030 的进度' })).toHaveAttribute('aria-valuetext', '0%，0 / 80 步');
    });

    it('任务读不到时照实说，不写成“没有任务”', async () => {
        const worker = makeWorker({
            state: 'error',
            state_text: '异常',
            message: '这台上的 Flamenco Manager 没有响应，提交不了任务',
            counts: null,
            load: null,
        });
        await openWith(server, makeBoard({ workers: [worker] }));
        const a = within(card('Render-A'));

        expect(a.getByRole('alert')).toHaveTextContent('这台上的 Flamenco Manager 没有响应，提交不了任务');
        expect(a.getByText('现在读不到这台的任务。')).toBeInTheDocument();
        expect(a.queryByText('没有任务')).not.toBeInTheDocument();
    });

    it('没有异常的不显示原因', async () => {
        await openWith(server, sampleBoard());

        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });
});

describe('需要留意的事', () => {
    it('server 的配置有问题时写在最上面', async () => {
        const problem = '还没有配置加入口令（BW_TOKEN），任何 blender worker 都连不上来';
        await openWith(server, makeBoard({ problems: [problem] }));

        const attention = screen.getByRole('region', { name: '需要留意' });
        expect(within(attention).getByRole('alert')).toHaveTextContent(`server 报告：${problem}`);
        // 同时照常显示下面的内容
        expect(screen.getByRole('heading', { level: 2, name: '还没有 blender worker 连上来' })).toBeInTheDocument();
        expect(attention.compareDocumentPosition(screen.getByRole('heading', { name: '还没有 blender worker 连上来' }))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    });

    it('有机器被拒绝加入时，写明是谁、从哪里来、为什么、什么时候', async () => {
        await openWith(server, sampleBoard());

        const note = within(screen.getByRole('region', { name: '需要留意' })).getByRole('note');
        expect(note).toHaveTextContent('Render-A（来自 10.20.3.57）想加入，被 server 拒绝了（最近一次：3 分钟前）。');
        expect(note).toHaveTextContent(
            '名字“Render-A”对应的地址 /w/render-a 已经被另一台在线的 blender worker 占用（Render-A，来自 10.20.3.41）。请给这台换一个名字（BW_WORKER_NAME）后重启 daemon',
        );
        expect(within(note).getByText('3 分钟前')).toHaveAttribute('datetime', '2026-12-26T02:27:00Z');
    });

    it('几条都列出来，哪怕内容一样', async () => {
        const refused = { name: 'Render-A', slug: 'render-a', remote: '', reason: '名字重复', at: null };
        await openWith(server, makeBoard({ problems: ['问题一', '问题二'], refused: [refused, refused] }));

        const attention = within(screen.getByRole('region', { name: '需要留意' }));
        expect(attention.getAllByRole('alert').map((item) => item.textContent)).toEqual(['server 报告：问题一', 'server 报告：问题二']);
        expect(attention.getAllByRole('note')).toHaveLength(2);
        expect(attention.getAllByRole('note')[0]).toHaveTextContent('Render-A（来自 未知地址）想加入，被 server 拒绝了。名字重复');
    });

    it('没有要留意的事时不占地方', async () => {
        await openWith(server, makeBoard({ workers: [makeWorker()] }));

        expect(screen.queryByRole('region', { name: '需要留意' })).not.toBeInTheDocument();
        expect(screen.queryByRole('note')).not.toBeInTheDocument();
    });
});

describe('复制', () => {
    it('点提交地址旁边的按钮，复制的就是这台的提交地址', async () => {
        const copied = installClipboard();
        await openWith(server, sampleBoard());
        const user = setupUser();

        const button = screen.getByRole('button', { name: '复制 Render-A 的提交地址' });
        await user.click(button);
        await advance(0);

        expect(copied.text).toBe(`${SERVER_URL}/w/render-a`);
        expect(button).toHaveTextContent('已复制');
        expect(within(card('Render-A')).getByRole('status')).toHaveTextContent('已复制');
    });

    it('每台各有自己的复制按钮', async () => {
        const copied = installClipboard();
        await openWith(server, sampleBoard());
        const user = setupUser();

        await user.click(screen.getByRole('button', { name: '复制 render-c 的提交地址' }));
        await advance(0);

        expect(copied.text).toBe(`${SERVER_URL}/w/render-c`);
        expect(screen.getByRole('button', { name: '复制 Render-A 的提交地址' })).toHaveTextContent(/^复制$/);
    });

    it('自动刷新不会把“已复制”冲掉；过一会儿它自己变回“复制”', async () => {
        installClipboard();
        await openWith(server, sampleBoard());
        const user = setupUser();
        const button = screen.getByRole('button', { name: '复制 Render-A 的提交地址' });
        await advance(4000);

        await user.click(button);
        await advance(1000);

        expect(server.calls).toHaveLength(2);
        expect(screen.getByRole('button', { name: '复制 Render-A 的提交地址' })).toHaveTextContent('已复制');

        await advance(1500);

        expect(screen.getByRole('button', { name: '复制 Render-A 的提交地址' })).toHaveTextContent(/^复制$/);
    });

    it('浏览器不让复制时，请人手动复制', async () => {
        Object.defineProperty(document, 'execCommand', { configurable: true, value: jest.fn(() => false) });
        await openWith(server, sampleBoard());
        const user = setupUser();

        await user.click(screen.getByRole('button', { name: '复制 Render-A 的提交地址' }));
        await advance(0);

        expect(within(card('Render-A')).getByRole('status')).toHaveTextContent('浏览器不让自动复制，请手动选中上面的文字复制。');
    });

    it('接入用的命令也可以复制，两行都在', async () => {
        const copied = installClipboard();
        await openWith(server, makeBoard());
        const user = setupUser();

        await user.click(screen.getByRole('button', { name: '复制加入 blender worker 的命令' }));
        await advance(0);
        expect(copied.text).toBe(WORKER_COMMAND);

        await user.click(screen.getByRole('button', { name: '复制安装 Skill 的命令' }));
        await advance(0);
        expect(copied.text).toBe(SKILL_COMMAND);
    });
});

describe('如何接入', () => {
    it('有 blender worker 时收起来放在最后，点开是那两条命令', async () => {
        await openWith(server, sampleBoard());
        const user = setupUser();
        const heading = screen.getByRole('heading', { level: 2, name: '如何接入' });
        const details = heading.closest('details') as HTMLDetailsElement;

        expect(details.open).toBe(false);
        expect(screen.getByText(SKILL_COMMAND)).not.toBeVisible();
        const articles = screen.getAllByRole('article');
        expect(articles[articles.length - 1].compareDocumentPosition(details)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

        await user.click(heading);

        expect(details.open).toBe(true);
        expect(screen.getByText(SKILL_COMMAND)).toBeVisible();
        expect(screen.getByRole('heading', { level: 3, name: '加入一台 blender worker' })).toBeVisible();
        expect(screen.getByRole('heading', { level: 3, name: '让 agent worker 提交渲染' })).toBeVisible();
        expect(copyable().slice(-2)).toEqual([WORKER_COMMAND, SKILL_COMMAND]);
    });

    it('点开之后，自动刷新不会把它收回去', async () => {
        await openWith(server, sampleBoard());
        const user = setupUser();
        await user.click(screen.getByRole('heading', { level: 2, name: '如何接入' }));

        await advance(10000);

        expect(server.calls).toHaveLength(3);
        expect((screen.getByRole('heading', { level: 2, name: '如何接入' }).closest('details') as HTMLDetailsElement).open).toBe(true);
        expect(screen.getByText(SKILL_COMMAND)).toBeVisible();
    });
});
