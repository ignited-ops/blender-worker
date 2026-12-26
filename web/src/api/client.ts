/**
 * 访问 server 的唯一出口。页面和组件不直接调 fetch，都经过这里：
 * 统一拼地址、设超时，并把各种失败整理成 ApiError（带一句能直接给人看的话）。
 *
 * 看板只读：这里只发 GET，不带口令，也不带 cookie。
 */
import { getApiBase } from './config';

export const API_PREFIX = '/api/board/v1';

const DEFAULT_TIMEOUT_MS = 20000;

export class ApiError extends Error {
    /** HTTP 状态码；没连上 server 时为 0 */
    status: number;

    /** 错误代号：server 返回的 error 字段，或 network / timeout / aborted / http_error / bad_response */
    code: string;

    constructor(status: number, code: string, message: string) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
        this.code = code;
        Object.setPrototypeOf(this, ApiError.prototype);
    }
}

export interface RequestOptions {
    signal?: AbortSignal;
    timeoutMs?: number;
}

export function buildUrl(base: string, path: string): string {
    return `${base}${API_PREFIX}${path}`;
}

export function toApiError(error: unknown): ApiError {
    if (error instanceof ApiError) {
        return error;
    }
    return new ApiError(0, 'unknown', error instanceof Error ? error.message : '出了点问题');
}

/** 这个页面自己的地址，例如 http://board.example.internal */
function pageOrigin(): string {
    return typeof window !== 'undefined' ? window.location.origin : '';
}

/** 请求发到了哪里。出错的说明里都带上它：地址没配或者配错是最常见的原因。 */
function describeTarget(base: string): string {
    return base ? `server（${base}）` : `这个页面自己的地址（${pageOrigin()}，没有配置 BW_API_BASE）`;
}

function addressAdvice(base: string): string {
    return base ? 'BW_API_BASE 可能填错了' : '请把 server 的地址填进 BW_API_BASE';
}

/**
 * 请求根本没有得到回应时的说明。浏览器不会告诉页面具体原因：地址不对、server 没有运行、
 * 跨域读取被拦掉（server 没有放行这个页面），在这里看到的都一样，所以把要检查的几项都列出来。
 */
function networkMessage(base: string): string {
    const origin = pageOrigin();
    if (!base) {
        return (
            `连不上 server。没有配置 BW_API_BASE，所以访问的是这个页面自己的地址（${origin}）。` +
            'server 在别的地址时，请把它填进 BW_API_BASE，并把这个页面的地址加进 server 的 BW_BOARD_ORIGINS；' +
            '地址没错的话，请确认 server 正在运行。'
        );
    }
    const mixed =
        /^https:/i.test(origin) && /^http:/i.test(base)
            ? '另外，这个页面是 https 而 server 的地址是 http，浏览器会拦掉这样的请求（本机地址除外）：server 也要能用 https 访问。'
            : '';
    return (
        `连不上 server（${base}）。请确认 server 的地址（环境变量 BW_API_BASE）填对了、server 正在运行，` +
        `并且 server 的 BW_BOARD_ORIGINS 里有这个页面的地址（${origin}）。${mixed}`
    );
}

interface RawResponse {
    status: number;
    ok: boolean;
    text: string;
}

/**
 * 发出请求并把回应的内容读完。超时、被调用方取消、连不上，分别整理成不同的 ApiError。
 * 超时和取消管到内容读完为止：只收到响应头、内容迟迟读不完，同样会超时，不会一直挂着。
 */
async function exchange(url: string, base: string, options: RequestOptions): Promise<RawResponse> {
    const timeoutMs = options.timeoutMs === undefined ? DEFAULT_TIMEOUT_MS : options.timeoutMs;
    const controller = new AbortController();
    const outer = options.signal;
    let timedOut = false;
    const timer = setTimeout(() => {
        timedOut = true;
        controller.abort();
    }, timeoutMs);
    const forwardAbort = () => controller.abort();
    if (outer && outer.aborted) {
        controller.abort();
    } else if (outer) {
        outer.addEventListener('abort', forwardAbort);
    }

    try {
        // 只带 Accept，不加别的请求头：跨域时多一个自定义的请求头，浏览器就要先发预检请求，而 server 没有放行任何额外的请求头
        const response = await fetch(url, {
            method: 'GET',
            headers: { Accept: 'application/json' },
            credentials: 'omit',
            cache: 'no-store',
            signal: controller.signal,
        });
        const text = await response.text();
        return { status: response.status, ok: response.ok, text };
    } catch (error) {
        if (timedOut) {
            throw new ApiError(0, 'timeout', `${describeTarget(base)}在 ${Math.round(timeoutMs / 1000)} 秒内没有回应。`);
        }
        if (outer && outer.aborted) {
            throw new ApiError(0, 'aborted', '请求已取消');
        }
        throw new ApiError(0, 'network', networkMessage(base));
    } finally {
        clearTimeout(timer);
        if (outer) {
            outer.removeEventListener('abort', forwardAbort);
        }
    }
}

function parseJson(text: string): unknown {
    try {
        return text ? JSON.parse(text) : null;
    } catch (error) {
        return null;
    }
}

/**
 * 出错的回应整理成 ApiError。server 自己报的错带着代号和一句给人看的话
 * （forbidden、origin_not_allowed、board_failed……），原样用；别的回应（网关的错误页、别的服务）只能按状态码说明。
 */
function httpError(status: number, data: unknown, base: string): ApiError {
    const payload = (data && typeof data === 'object' ? data : {}) as { error?: unknown; message?: unknown };
    const code = typeof payload.error === 'string' && payload.error ? payload.error : 'http_error';
    if (typeof payload.message === 'string' && payload.message) {
        return new ApiError(status, code, payload.message);
    }
    if (status >= 500) {
        return new ApiError(status, code, `${describeTarget(base)}返回了 HTTP ${status}，没有附带说明。可能是 server 或者它前面的网关出了问题。`);
    }
    return new ApiError(status, code, `${describeTarget(base)}返回了 HTTP ${status}，这不是看板接口应有的回应。${addressAdvice(base)}。`);
}

/**
 * 读 server 上的一个地址，得到 JSON。accept 用来确认拿到的确实是想要的那种数据：
 * 地址填错时，别的服务也可能回一段像模像样的内容。
 */
export async function getJson<T>(path: string, accept: (data: unknown) => data is T, options: RequestOptions = {}): Promise<T> {
    const base = getApiBase();
    const response = await exchange(buildUrl(base, path), base, options);
    const data = parseJson(response.text);
    if (!response.ok) {
        throw httpError(response.status, data, base);
    }
    if (!accept(data)) {
        throw new ApiError(response.status, 'bad_response', `${describeTarget(base)}返回的不是看板数据。${addressAdvice(base)}。`);
    }
    return data;
}
