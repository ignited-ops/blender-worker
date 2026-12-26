/**
 * Next.js 的配置。
 *
 * 用到的环境变量：
 *   BW_BASE_PATH   页面的访问前缀，例如 /board；默认没有前缀。它在构建时写进页面引用的资源地址里，
 *                  所以构建和运行时要给同样的值
 *   BW_API_BASE    server（Python 服务）的地址，页面在浏览器里直接访问它。每次请求时读取，不在这里配置，
 *                  见 pages/_document.tsx
 *   PORT           监听端口，默认 3000（由 next start 和 next dev 自己读取）
 */
// 和 src/api/config.ts 里的 normalizeBasePath 是同一个规则：以 / 开头、不以 / 结尾
const rawBasePath = (process.env.BW_BASE_PATH || '').trim().replace(/\/+$/, '');
const basePath = rawBasePath && rawBasePath.charAt(0) !== '/' ? `/${rawBasePath}` : rawBasePath;

/** @type {import('next').NextConfig} */
const nextConfig = {
    reactStrictMode: true,
    poweredByHeader: false,
    basePath,
    // 开发时除了 localhost，也允许用 127.0.0.1 打开页面；不加的话，改完代码页面不会自动更新
    allowedDevOrigins: ['127.0.0.1'],
};

export default nextConfig;
