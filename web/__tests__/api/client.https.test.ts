/**
 * 这个文件里，页面自己的地址是 https 的（别的测试里是 http）。
 *
 * @jest-environment-options {"url": "https://board.example.internal/"}
 */
import { fetchBoard } from '../../src/api';
import { ApiError, toApiError } from '../../src/api/client';
import { FakeServer, installFakeServer } from '../helpers/fakeServer';

let server: FakeServer;

beforeEach(() => {
    server = installFakeServer();
    server.on('/board', { networkError: true });
});

async function failure(promise: Promise<unknown>): Promise<ApiError> {
    try {
        await promise;
    } catch (error) {
        return toApiError(error);
    }
    throw new Error('应该失败的请求成功了');
}

describe('https 的页面连不上 server', () => {
    it('server 的地址是 http 时，提醒浏览器会拦掉这样的请求', async () => {
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal' };

        const error = await failure(fetchBoard());

        expect(error.code).toBe('network');
        expect(error.message).toContain('BW_BOARD_ORIGINS 里有这个页面的地址（https://board.example.internal）');
        expect(error.message).toContain('这个页面是 https 而 server 的地址是 http，浏览器会拦掉这样的请求（本机地址除外）：server 也要能用 https 访问。');
    });

    it('server 的地址也是 https 时不提', async () => {
        window.__BW_CONFIG__ = { apiBase: 'https://render.example.internal' };

        const error = await failure(fetchBoard());

        expect(error.code).toBe('network');
        expect(error.message).toContain('连不上 server（https://render.example.internal）');
        expect(error.message).not.toContain('拦掉');
    });
});
