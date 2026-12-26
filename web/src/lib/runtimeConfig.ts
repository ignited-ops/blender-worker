/**
 * 部署时的配置怎么交给浏览器：服务端渲染页面时读环境变量，写成页面里的一小段脚本，
 * 浏览器里的代码再从 window.__BW_CONFIG__ 读（见 src/api/config.ts）。
 * 环境变量在每次请求时读取，改完重启即可，不需要重新构建。
 */
import { normalizeApiBase, normalizeBasePath, RuntimeConfig } from '../api/config';

/**
 *   BW_API_BASE  server（Python 服务）的地址，例如 http://render.example.internal
 *   BW_BASE_PATH 这个页面自己的访问前缀，例如 /board；默认没有前缀。构建和运行时要给同样的值，见 next.config.mjs
 */
export function readRuntimeConfig(env: { [name: string]: string | undefined }): RuntimeConfig {
    return {
        apiBase: normalizeApiBase(env.BW_API_BASE || ''),
        basePath: normalizeBasePath(env.BW_BASE_PATH),
    };
}

/** 写进页面 <script> 的那一句。转义 <，避免配置里的内容把 <script> 提前结束。 */
export function configScript(config: RuntimeConfig): string {
    return `window.__BW_CONFIG__=${JSON.stringify(config).replace(/</g, '\\u003c')};`;
}
