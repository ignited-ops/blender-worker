/**
 * 部署时的配置，以及浏览器里怎么读到它。
 *
 * 配置只来自环境变量：服务端渲染页面时把它写进页面（见 src/lib/runtimeConfig.ts 和 pages/_document.tsx），
 * 浏览器里的代码从 window.__BW_CONFIG__ 读。看板只读，浏览器里不保存任何设置。
 */

export interface RuntimeConfig {
    /** server 的地址（环境变量 BW_API_BASE）。为空表示 server 和这个页面在同一个地址。 */
    apiBase: string;
    /** 这个页面的访问前缀（环境变量 BW_BASE_PATH）。没有前缀时为空。 */
    basePath: string;
}

declare global {
    interface Window {
        __BW_CONFIG__?: Partial<RuntimeConfig>;
    }
}

/** server 地址的规范写法：去掉首尾空格和结尾的 / */
export function normalizeApiBase(value: string): string {
    return value.trim().replace(/\/+$/, '');
}

/** 访问前缀的规范写法：以 / 开头、不以 / 结尾；没有前缀时为空 */
export function normalizeBasePath(value: string | undefined): string {
    const path = (value || '').trim().replace(/\/+$/, '');
    return path && path.charAt(0) !== '/' ? `/${path}` : path;
}

/** 浏览器里实际使用的 server 地址。为空表示和这个页面同一个地址。 */
export function getApiBase(): string {
    if (typeof window === 'undefined') {
        return '';
    }
    return normalizeApiBase((window.__BW_CONFIG__ && window.__BW_CONFIG__.apiBase) || '');
}
