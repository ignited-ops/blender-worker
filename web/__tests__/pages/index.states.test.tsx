/**
 * 看板页面的各种状态：第一次加载、还没有 blender worker、加载失败、自动刷新、刷新失败。
 */
import { act, screen, within } from '@testing-library/react';
import {
    advance,
    BOARD_FAILED,
    card,
    copyable,
    endBoardTest,
    hydrate,
    open,
    openWith,
    serverHtml,
    setHidden,
    setupUser,
    show,
    SKILL_COMMAND,
    startBoardTest,
    WORKER_COMMAND,
} from '../helpers/boardPage';
import type { FakeServer } from '../helpers/fakeServer';
import { makeBoard, makeWorker, sampleBoard } from '../helpers/fixtures';

let server: FakeServer;

beforeEach(() => {
    server = startBoardTest();
});

afterEach(endBoardTest);

describe('第一次加载', () => {
    it('数据还没回来时显示占位；标题和刷新按钮已经在了', () => {
        server.on('/board', { hang: true });

        show();

        expect(screen.getByRole('heading', { level: 1, name: 'Blender 渲染看板' })).toBeInTheDocument();
        expect(document.title).toBe('Blender 渲染看板');
        expect(screen.getByRole('status', { name: '正在加载看板' })).toHaveAttribute('aria-busy', 'true');
        expect(screen.getByRole('button', { name: '刷新' })).toBeDisabled();
        expect(screen.queryByRole('article')).not.toBeInTheDocument();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.queryByText(/更新$/)).not.toBeInTheDocument();
    });

    it('服务端渲染出来的就是占位，不发请求；浏览器接手时内容对得上，然后才去取数据', async () => {
        server.on('/board', sampleBoard());
        const errors = jest.spyOn(console, 'error').mockImplementation(() => undefined);

        const html = serverHtml();

        expect(html).toContain('Blender 渲染看板');
        expect(html).toContain('正在加载看板');
        expect(html).not.toContain('<time');
        expect(server.calls).toHaveLength(0);

        // 浏览器接手的时刻总比服务端渲染晚
        jest.setSystemTime(Date.now() + 90 * 1000);
        hydrate(html);
        await advance(0);

        expect(errors).not.toHaveBeenCalled();
        expect(server.calls).toHaveLength(1);
        expect(card('Render-A')).toBeInTheDocument();
        errors.mockRestore();
    });

    it('读的是 server 的看板接口：没有配置 server 地址时读页面自己的地址', async () => {
        await openWith(server, makeBoard());

        expect(server.calls).toHaveLength(1);
        expect(server.calls[0].url).toBe('/api/board/v1/board');
    });

    it('配置了 server 地址时读那个地址', async () => {
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal/' };

        await openWith(server, makeBoard());

        expect(server.calls).toHaveLength(1);
        expect(server.calls[0].url).toBe('http://render.example.internal/api/board/v1/board');
    });

    it('有了数据占位就消失，并写上数据是什么时候更新的', async () => {
        await openWith(server, sampleBoard());

        expect(screen.queryByRole('status', { name: '正在加载看板' })).not.toBeInTheDocument();
        expect(screen.getByText('刚刚').parentElement).toHaveTextContent(/^刚刚更新$/);
        expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled();
    });
});

describe('还没有 blender worker', () => {
    it('说明机器连上来后会自动出现，并给出接入用的两条命令', async () => {
        await openWith(server, makeBoard());

        expect(screen.getByRole('heading', { level: 2, name: '还没有 blender worker 连上来' })).toBeInTheDocument();
        expect(
            screen.getByText('机器不用在这里登记：在渲染用的机器上运行下面的安装命令，它的 daemon 连上 server 后，这台机器就自动出现在这里。'),
        ).toBeInTheDocument();
        expect(screen.getByRole('heading', { level: 3, name: '加入一台 blender worker' })).toBeInTheDocument();
        expect(screen.getByRole('heading', { level: 3, name: '让 agent worker 提交渲染' })).toBeInTheDocument();
        expect(copyable()).toEqual([WORKER_COMMAND, SKILL_COMMAND]);
        expect(screen.getByText(SKILL_COMMAND)).toBeVisible();
    });

    it('没有卡片，没有汇总，命令也不用再点开', async () => {
        await openWith(server, makeBoard());

        expect(screen.queryByRole('article')).not.toBeInTheDocument();
        expect(screen.queryByText(/台 blender worker，/)).not.toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: '如何接入' })).not.toBeInTheDocument();
        expect(document.querySelector('details')).toBeNull();
        expect(screen.queryByText(/server 刚启动/)).not.toBeInTheDocument();
    });

    it('server 刚启动时，说明各台正在重新连上来', async () => {
        await openWith(server, makeBoard({ settling: true }));

        expect(screen.getByRole('heading', { level: 2, name: '还没有 blender worker 连上来' })).toBeInTheDocument();
        expect(screen.getByText('server 刚启动，各台 blender worker 的 daemon 正在重新连上来，稍等一会儿它们就会出现。')).toBeInTheDocument();
        expect(copyable()).toEqual([WORKER_COMMAND, SKILL_COMMAND]);
    });

    it('命令里的地址是看板数据里 server 的地址', async () => {
        await openWith(server, makeBoard({ server_url: 'https://render.example.internal:8443' }));

        expect(copyable()).toEqual([
            'curl -fsSL https://render.example.internal:8443/_dl/install.sh -o bw-install.sh\n' +
                'BW_SERVER_URL=https://render.example.internal:8443 BW_TOKEN=<加入口令> BW_WORKER_NAME=<这台的名字> bash bw-install.sh',
            'curl -fsSL https://render.example.internal:8443/_dl/install-skill.sh | bash',
        ]);
    });

    it('第一台连上来之后，换成它的卡片', async () => {
        await openWith(server, makeBoard());
        expect(screen.queryByRole('article')).not.toBeInTheDocument();

        server.on('/board', makeBoard({ workers: [makeWorker()] }));
        await advance(5000);

        expect(card('Render-A')).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: '还没有 blender worker 连上来' })).not.toBeInTheDocument();
    });
});

describe('第一次加载失败', () => {
    it('连不上 server 时说明要检查什么，并给出重试按钮', async () => {
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal' };
        server.on('/board', { networkError: true });

        await open();

        const alert = screen.getByRole('alert');
        expect(within(alert).getByRole('heading', { level: 2, name: '加载失败' })).toBeInTheDocument();
        expect(alert).toHaveTextContent(
            '连不上 server（http://render.example.internal）。请确认 server 的地址（环境变量 BW_API_BASE）填对了、server 正在运行，' +
                `并且 server 的 BW_BOARD_ORIGINS 里有这个页面的地址（${window.location.origin}）。`,
        );
        expect(alert).toHaveTextContent('页面每 5 秒会自动再试一次。');
        expect(within(alert).getByRole('button', { name: '重试' })).toBeEnabled();
        expect(screen.queryByRole('status', { name: '正在加载看板' })).not.toBeInTheDocument();
        expect(screen.queryByRole('article')).not.toBeInTheDocument();
    });

    it.each([
        [
            '不在放行的网段里',
            { status: 403, body: { error: 'forbidden', message: '你的地址 10.9.8.7 不在允许访问的网段内' } },
            '你的地址 10.9.8.7 不在允许访问的网段内',
        ],
        [
            '这个页面的地址不在 server 的名单里',
            {
                status: 403,
                body: {
                    error: 'origin_not_allowed',
                    message: '看板前端的地址 http://board.test 不在允许名单内。请部署 server 的人把它加到 BW_BOARD_ORIGINS。',
                },
            },
            '看板前端的地址 http://board.test 不在允许名单内。请部署 server 的人把它加到 BW_BOARD_ORIGINS。',
        ],
        ['server 没取到数据', BOARD_FAILED, '看板数据没有取到，请查看 server 的日志。提交和渲染不受影响。'],
    ])('%s时，显示 server 给的说明', async (_what, reply, text) => {
        server.on('/board', reply);

        await open();

        expect(screen.getByRole('alert')).toHaveTextContent(text);
        expect(screen.getByRole('button', { name: '重试' })).toBeInTheDocument();
    });

    it('点“重试”再取一次，取到了就显示看板', async () => {
        server.on('/board', { networkError: true });
        await open();
        const user = setupUser();
        expect(server.calls).toHaveLength(1);

        server.on('/board', sampleBoard());
        await user.click(screen.getByRole('button', { name: '重试' }));
        await advance(0);

        expect(server.calls).toHaveLength(2);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(card('Render-A')).toBeInTheDocument();
    });

    it('重试还是失败时，仍然显示出错的说明', async () => {
        server.on('/board', BOARD_FAILED);
        await open();
        const user = setupUser();

        await user.click(screen.getByRole('button', { name: '重试' }));
        await advance(0);

        expect(server.calls).toHaveLength(2);
        expect(screen.getByRole('alert')).toHaveTextContent('看板数据没有取到');
        expect(screen.getByRole('button', { name: '重试' })).toBeEnabled();
    });

    it('不点也会每 5 秒自动再试', async () => {
        server.on('/board', { networkError: true });
        await open();
        expect(screen.getByRole('alert')).toHaveTextContent('加载失败');

        await advance(5000);
        expect(server.calls).toHaveLength(2);
        expect(screen.getByRole('alert')).toHaveTextContent('加载失败');

        server.on('/board', sampleBoard());
        await advance(5000);

        expect(server.calls).toHaveLength(3);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(card('Render-A')).toBeInTheDocument();
    });

    it('server 一直不回应时，20 秒后按超时处理', async () => {
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal' };
        server.on('/board', { hang: true });
        await open();

        await advance(19999);
        expect(screen.getByRole('status', { name: '正在加载看板' })).toBeInTheDocument();

        await advance(1);

        expect(screen.getByRole('alert')).toHaveTextContent('server（http://render.example.internal）在 20 秒内没有回应。');
    });
});

describe('自动刷新', () => {
    it('每 5 秒取一次，页面跟着更新', async () => {
        await openWith(server, sampleBoard());
        expect(server.calls).toHaveLength(1);

        await advance(4999);
        expect(server.calls).toHaveLength(1);

        const next = sampleBoard();
        next.workers[0].jobs[0] = { ...next.workers[0].jobs[0], steps_completed: 125, progress: 0.5 };
        server.on('/board', next);
        await advance(1);

        expect(server.calls).toHaveLength(2);
        const bar = screen.getByRole('progressbar', { name: '片头_v3-20261226-101500 的进度' });
        expect(bar).toHaveAttribute('aria-valuenow', '50');
        expect(bar).toHaveAttribute('aria-valuetext', '50%，125 / 250 步');

        await advance(5000);
        expect(server.calls).toHaveLength(3);
    });

    it('页面在后台时暂停，切回来马上刷新', async () => {
        await openWith(server, sampleBoard());

        setHidden(true);
        await advance(60000);
        expect(server.calls).toHaveLength(1);

        act(() => setHidden(false));
        await advance(0);
        expect(server.calls).toHaveLength(2);
    });

    it('点“刷新”马上取一次', async () => {
        await openWith(server, sampleBoard());
        const user = setupUser();

        server.on('/board', makeBoard({ workers: [makeWorker({ slug: 'render-d', name: 'render-d' })] }));
        await user.click(screen.getByRole('button', { name: '刷新' }));
        await advance(0);

        expect(server.calls).toHaveLength(2);
        expect(card('render-d')).toBeInTheDocument();
        expect(screen.queryByRole('article', { name: 'Render-A' })).not.toBeInTheDocument();
        expect(screen.getByText('1 台 blender worker，1 台在线；0 个任务渲染中，0 个排队中。')).toBeInTheDocument();
    });

    it('刷新按钮用键盘也能按：它是页面上第一个能聚焦的东西', async () => {
        await openWith(server, sampleBoard());
        const user = setupUser();

        await user.tab();
        expect(screen.getByRole('button', { name: '刷新' })).toHaveFocus();

        await user.keyboard('{Enter}');
        await advance(0);

        expect(server.calls).toHaveLength(2);
    });

    it('只读：只发 GET，不带 cookie 和口令，页面上没有可以填写的东西', async () => {
        await openWith(server, sampleBoard());
        const user = setupUser();
        await user.click(screen.getByRole('button', { name: '刷新' }));
        await advance(5000);

        expect(server.calls.length).toBeGreaterThanOrEqual(3);
        server.calls.forEach((call) => {
            expect(call.method).toBe('GET');
            expect(call.path).toBe('/board');
            expect(call.credentials).toBe('omit');
            expect(call.headers).toEqual({ Accept: 'application/json' });
        });
        expect(document.querySelector('form, input, select, textarea')).toBeNull();
    });
});

describe('刷新失败', () => {
    it('继续显示之前的数据，并提示可能已经过时、会自动重试', async () => {
        await openWith(server, sampleBoard());

        server.on('/board', BOARD_FAILED);
        await advance(5000);

        expect(screen.getByRole('alert')).toHaveTextContent(
            '刷新失败，下面显示的是之前的数据，可能已经过时；页面会自动重试。看板数据没有取到，请查看 server 的日志。提交和渲染不受影响。',
        );
        expect(screen.getAllByRole('article')).toHaveLength(3);
        expect(screen.getByRole('progressbar', { name: '片头_v3-20261226-101500 的进度' })).toHaveAttribute('aria-valuenow', '17');
        expect(screen.getByText('3 台 blender worker，2 台在线；1 个任务渲染中，1 个排队中。')).toBeInTheDocument();
        expect(screen.queryByRole('heading', { name: '加载失败' })).not.toBeInTheDocument();
    });

    it('连不上时，提示里带着要检查什么', async () => {
        await openWith(server, sampleBoard());

        server.on('/board', { networkError: true });
        await advance(5000);

        expect(screen.getByRole('alert')).toHaveTextContent('刷新失败，下面显示的是之前的数据，可能已经过时；页面会自动重试。连不上 server。');
        expect(screen.getByRole('alert')).toHaveTextContent('BW_API_BASE');
        expect(screen.getByRole('alert')).toHaveTextContent('BW_BOARD_ORIGINS');
        expect(screen.getAllByRole('article')).toHaveLength(3);
    });

    it('更新时间还是上一次成功的时间', async () => {
        await openWith(server, sampleBoard());

        server.on('/board', BOARD_FAILED);
        await advance(10000);

        expect(server.calls).toHaveLength(3);
        expect(screen.getByText('10 秒前').parentElement).toHaveTextContent(/^10 秒前更新$/);
    });

    it('之后刷新成功，提示消失，数据是新的', async () => {
        await openWith(server, sampleBoard());
        server.on('/board', BOARD_FAILED);
        await advance(5000);
        expect(screen.getByRole('alert')).toBeInTheDocument();

        server.on('/board', makeBoard({ workers: [makeWorker({ slug: 'render-d', name: 'render-d' })] }));
        await advance(5000);

        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(card('render-d')).toBeInTheDocument();
        expect(screen.getByText('刚刚').parentElement).toHaveTextContent(/^刚刚更新$/);
    });

    it('提示里的“重试”马上再取一次', async () => {
        await openWith(server, sampleBoard());
        server.on('/board', BOARD_FAILED);
        await advance(5000);
        const user = setupUser();

        server.on('/board', sampleBoard());
        await user.click(within(screen.getByRole('alert')).getByRole('button', { name: '重试' }));
        await advance(0);

        expect(server.calls).toHaveLength(3);
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });
});
