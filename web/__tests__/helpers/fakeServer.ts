/**
 * 测试用的假 server：接管 fetch，按路径返回预先准备好的内容，并记下每一次请求。
 * 路径不带 /api/board/v1 前缀，例如 on('/board', {...})。
 */
import { API_PREFIX } from '../../src/api/client';

export interface Call {
    method: string;
    /** 不带前缀的路径，例如 /board */
    path: string;
    /** 请求的完整地址 */
    url: string;
    headers: { [name: string]: string };
    credentials: string | undefined;
}

export interface Reply {
    status?: number;
    body?: unknown;
    /** 原样返回的文本（用来模拟返回的不是 JSON） */
    text?: string;
    /** 永远不返回，直到请求被取消 */
    hang?: boolean;
    /** 响应头马上回来，但内容一直读不完，直到请求被取消 */
    stallBody?: boolean;
    /** 模拟连不上（浏览器拦掉跨域读取时，页面看到的也是这个） */
    networkError?: boolean;
}

/** 返回 Reply（指定状态码等），或者直接返回要作为 JSON 发回去的内容 */
type Handler = (call: Call) => unknown;

interface Route {
    path: string;
    handler: Handler;
}

function isReply(value: unknown): value is Reply {
    if (!value || typeof value !== 'object') {
        return false;
    }
    const keys = Object.keys(value);
    return keys.length > 0 && keys.every((key) => ['status', 'body', 'text', 'hang', 'stallBody', 'networkError'].indexOf(key) >= 0);
}

function abortError(): Error {
    const error = new Error('The operation was aborted.');
    error.name = 'AbortError';
    return error;
}

export class FakeServer {
    calls: Call[] = [];

    private routes: Route[] = [];

    /** 后注册的优先，方便在一个测试里中途改变接口的返回 */
    on(path: string, handler: Handler | object): this {
        const fn: Handler = typeof handler === 'function' ? (handler as Handler) : () => handler;
        this.routes.unshift({ path, handler: fn });
        return this;
    }

    fetch = (input: string, init: RequestInit = {}): Promise<unknown> => {
        const url = new URL(input, window.location.origin);
        const call: Call = {
            method: (init.method || 'GET').toUpperCase(),
            path: url.pathname.indexOf(API_PREFIX) === 0 ? url.pathname.slice(API_PREFIX.length) : url.pathname,
            url: input,
            headers: (init.headers || {}) as { [name: string]: string },
            credentials: init.credentials,
        };
        this.calls.push(call);

        const signal = init.signal as AbortSignal | undefined;
        if (signal && signal.aborted) {
            return Promise.reject(abortError());
        }
        const route = this.routes.filter((item) => item.path === call.path)[0];
        const raw = route ? route.handler(call) : { status: 404, text: '<html>Not Found</html>' };
        const reply: Reply = isReply(raw) ? raw : { status: 200, body: raw };

        if (reply.networkError) {
            return Promise.reject(new TypeError('Failed to fetch'));
        }
        if (reply.hang) {
            return new Promise((_resolve, reject) => {
                if (signal) {
                    signal.addEventListener('abort', () => reject(abortError()));
                }
            });
        }
        const status = reply.status === undefined ? 200 : reply.status;
        let text = '';
        if (reply.text !== undefined) {
            text = reply.text;
        } else if (reply.body !== undefined) {
            text = JSON.stringify(reply.body);
        }
        const stalled = (): Promise<string> =>
            new Promise((_resolve, reject) => {
                if (signal && signal.aborted) {
                    reject(abortError());
                } else if (signal) {
                    signal.addEventListener('abort', () => reject(abortError()));
                }
            });
        return Promise.resolve({
            status,
            ok: status >= 200 && status < 300,
            text: reply.stallBody ? stalled : () => Promise.resolve(text),
        });
    };
}

/** 装上假 server。每个测试开始时调用一次。 */
export function installFakeServer(): FakeServer {
    const server = new FakeServer();
    (global as unknown as { fetch: unknown }).fetch = jest.fn(server.fetch);
    return server;
}
