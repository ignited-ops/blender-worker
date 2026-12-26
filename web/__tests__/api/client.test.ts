import { fetchBoard } from '../../src/api';
import { ApiError, buildUrl, getJson, toApiError } from '../../src/api/client';
import { FakeServer, installFakeServer } from '../helpers/fakeServer';
import { makeBoard, sampleBoard } from '../helpers/fixtures';

let server: FakeServer;

beforeEach(() => {
    server = installFakeServer();
});

async function failure(promise: Promise<unknown>): Promise<ApiError> {
    try {
        await promise;
    } catch (error) {
        return toApiError(error);
    }
    throw new Error('应该失败的请求成功了');
}

/** 什么内容都接受：只测请求怎么发、失败怎么整理时用 */
function anything(data: unknown): data is unknown {
    return data !== undefined;
}

function useApiBase(apiBase: string): void {
    window.__BW_CONFIG__ = { apiBase };
}

describe('buildUrl', () => {
    it('配置了 server 地址时，拼在它后面', () => {
        expect(buildUrl('http://render.example.internal', '/board')).toBe('http://render.example.internal/api/board/v1/board');
    });

    it('没有配置 server 地址时，就是这个页面自己的地址上的路径', () => {
        expect(buildUrl('', '/board')).toBe('/api/board/v1/board');
    });
});

describe('fetchBoard', () => {
    it('读的是 server 上的看板接口，返回看板数据', async () => {
        useApiBase('http://render.example.internal/');
        const board = sampleBoard();
        server.on('/board', board);

        await expect(fetchBoard()).resolves.toEqual(board);

        expect(server.calls).toHaveLength(1);
        expect(server.calls[0].url).toBe('http://render.example.internal/api/board/v1/board');
        expect(server.calls[0].method).toBe('GET');
    });

    it('没有配置 server 地址时读这个页面自己的地址', async () => {
        server.on('/board', makeBoard());

        await fetchBoard();

        expect(server.calls[0].url).toBe('/api/board/v1/board');
    });

    it('只读，不带 cookie、口令和任何自定义的请求头', async () => {
        server.on('/board', makeBoard());

        await fetchBoard();

        expect(server.calls[0].credentials).toBe('omit');
        expect(server.calls[0].headers).toEqual({ Accept: 'application/json' });
    });

    it.each([
        ['不是 JSON', { status: 200, text: '<html>别的网站</html>' }],
        ['是 JSON 但不是看板数据', { status: 200, body: { ok: true } }],
        ['少了 blender worker 的列表', { status: 200, body: { ...makeBoard(), workers: undefined } }],
        ['是 null', { status: 200, text: 'null' }],
    ])('返回的%s时，提示 server 地址可能填错了', async (_what, reply) => {
        useApiBase('http://wrong.example.internal');
        server.on('/board', reply);

        const error = await failure(fetchBoard());

        expect(error.code).toBe('bad_response');
        expect(error.status).toBe(200);
        expect(error.message).toBe('server（http://wrong.example.internal）返回的不是看板数据。BW_API_BASE 可能填错了。');
    });
});

describe('server 报的错', () => {
    it('403 forbidden：所在的网络不在放行范围内，用 server 给的说明', async () => {
        server.on('/board', { status: 403, body: { error: 'forbidden', message: '你的地址 10.9.8.7 不在允许访问的网段内' } });

        const error = await failure(fetchBoard());

        expect(error).toBeInstanceOf(ApiError);
        expect(error.status).toBe(403);
        expect(error.code).toBe('forbidden');
        expect(error.message).toBe('你的地址 10.9.8.7 不在允许访问的网段内');
    });

    it('403 origin_not_allowed：这个页面的地址不在 server 的允许名单里，用 server 给的说明', async () => {
        const message = '看板前端的地址 http://board.test 不在允许名单内。请部署 server 的人把它加到 BW_BOARD_ORIGINS。';
        server.on('/board', { status: 403, body: { error: 'origin_not_allowed', message } });

        const error = await failure(fetchBoard());

        expect(error.status).toBe(403);
        expect(error.code).toBe('origin_not_allowed');
        expect(error.message).toBe(message);
    });

    it('500 board_failed：server 没取到看板数据，用 server 给的说明', async () => {
        const message = '看板数据没有取到，请查看 server 的日志。提交和渲染不受影响。';
        server.on('/board', { status: 500, body: { error: 'board_failed', message } });

        const error = await failure(fetchBoard());

        expect(error.status).toBe(500);
        expect(error.code).toBe('board_failed');
        expect(error.message).toBe(message);
    });

    it('有代号没有说明时，按状态码说明', async () => {
        useApiBase('http://render.example.internal');
        server.on('/board', { status: 403, body: { error: 'forbidden' } });

        const error = await failure(fetchBoard());

        expect(error.code).toBe('forbidden');
        expect(error.message).toContain('HTTP 403');
    });
});

describe('不是 server 的回应', () => {
    it('404：这个地址上没有看板接口，提示 server 地址可能填错了', async () => {
        useApiBase('http://wrong.example.internal');
        server.on('/board', { status: 404, text: '<html>Not Found</html>' });

        const error = await failure(fetchBoard());

        expect(error.status).toBe(404);
        expect(error.code).toBe('http_error');
        expect(error.message).toBe('server（http://wrong.example.internal）返回了 HTTP 404，这不是看板接口应有的回应。BW_API_BASE 可能填错了。');
    });

    it('404 而且没有配置 server 地址：说明请求发到了这个页面自己的地址，要去配置', async () => {
        server.on('/board', { status: 404, text: '<html>Not Found</html>' });

        const error = await failure(fetchBoard());

        expect(error.message).toBe(
            `这个页面自己的地址（${window.location.origin}，没有配置 BW_API_BASE）返回了 HTTP 404，这不是看板接口应有的回应。请把 server 的地址填进 BW_API_BASE。`,
        );
    });

    it('网关的 502：说明是 server 或网关出了问题', async () => {
        useApiBase('http://render.example.internal');
        server.on('/board', { status: 502, text: '<html>Bad Gateway</html>' });

        const error = await failure(fetchBoard());

        expect(error.status).toBe(502);
        expect(error.code).toBe('http_error');
        expect(error.message).toBe('server（http://render.example.internal）返回了 HTTP 502，没有附带说明。可能是 server 或者它前面的网关出了问题。');
    });
});

describe('连不上', () => {
    it('说明要检查的三件事：server 地址、server 是否在运行、server 的 BW_BOARD_ORIGINS', async () => {
        useApiBase('http://render.example.internal');
        server.on('/board', { networkError: true });

        const error = await failure(fetchBoard());

        expect(error.status).toBe(0);
        expect(error.code).toBe('network');
        expect(error.message).toBe(
            '连不上 server（http://render.example.internal）。请确认 server 的地址（环境变量 BW_API_BASE）填对了、server 正在运行，' +
                `并且 server 的 BW_BOARD_ORIGINS 里有这个页面的地址（${window.location.origin}）。`,
        );
    });

    it('没有配置 server 地址时，说明访问的是这个页面自己的地址', async () => {
        server.on('/board', { networkError: true });

        const error = await failure(fetchBoard());

        expect(error.code).toBe('network');
        expect(error.message).toContain(`没有配置 BW_API_BASE，所以访问的是这个页面自己的地址（${window.location.origin}）`);
        expect(error.message).toContain('BW_BOARD_ORIGINS');
        expect(error.message).toContain('请确认 server 正在运行');
    });

    it('读内容时连接断了，也报告为连不上', async () => {
        (global as unknown as { fetch: unknown }).fetch = jest.fn(() =>
            Promise.resolve({ status: 200, ok: true, text: () => Promise.reject(new TypeError('network error')) }),
        );

        const error = await failure(fetchBoard());

        expect(error.code).toBe('network');
    });
});

describe('超时和取消', () => {
    it('server 迟迟不回应时，等 20 秒后放弃，并说明等的是谁、等了多久', async () => {
        jest.useFakeTimers();
        try {
            useApiBase('http://render.example.internal');
            server.on('/board', { hang: true });

            const pending = failure(fetchBoard());
            jest.advanceTimersByTime(19999);
            await Promise.resolve();
            expect((global.fetch as jest.Mock).mock.calls[0][1].signal.aborted).toBe(false);

            jest.advanceTimersByTime(1);
            const error = await pending;

            expect(error.status).toBe(0);
            expect(error.code).toBe('timeout');
            expect(error.message).toBe('server（http://render.example.internal）在 20 秒内没有回应。');
        } finally {
            jest.useRealTimers();
        }
    });

    it('可以指定等多久', async () => {
        server.on('/board', { hang: true });

        const error = await failure(getJson('/board', anything, { timeoutMs: 20 }));

        expect(error.code).toBe('timeout');
    });

    it('响应头到了、内容却一直读不完，也算超时', async () => {
        server.on('/board', { stallBody: true });

        const error = await failure(getJson('/board', anything, { timeoutMs: 20 }));

        expect(error.code).toBe('timeout');
        expect(error.message).toContain('没有回应');
    });

    it('调用方取消时报告为已取消', async () => {
        server.on('/board', { hang: true });
        const controller = new AbortController();

        const pending = failure(fetchBoard(controller.signal));
        controller.abort();

        expect((await pending).code).toBe('aborted');
    });

    it('内容还没读完时调用方取消了，也报告为已取消', async () => {
        server.on('/board', { stallBody: true });
        const controller = new AbortController();

        const pending = failure(fetchBoard(controller.signal));
        await Promise.resolve();
        await Promise.resolve();
        controller.abort();

        expect((await pending).code).toBe('aborted');
    });

    it('调用方在发出前就取消了，也报告为已取消', async () => {
        server.on('/board', makeBoard());
        const controller = new AbortController();
        controller.abort();

        const error = await failure(fetchBoard(controller.signal));

        expect(error.code).toBe('aborted');
    });

    it('成功之后不再留着超时的定时器', async () => {
        jest.useFakeTimers();
        try {
            server.on('/board', makeBoard());

            await fetchBoard();

            expect(jest.getTimerCount()).toBe(0);
        } finally {
            jest.useRealTimers();
        }
    });
});

describe('toApiError', () => {
    it('原样返回 ApiError', () => {
        const error = new ApiError(403, 'forbidden', '不在允许访问的网段内');
        expect(toApiError(error)).toBe(error);
    });

    it('把别的错误包起来', () => {
        expect(toApiError(new Error('boom')).message).toBe('boom');
        expect(toApiError('x').code).toBe('unknown');
    });
});
