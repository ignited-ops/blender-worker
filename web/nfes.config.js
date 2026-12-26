/**
 * NFES 运行配置。
 *
 * 需要按实际情况调整的只有环境变量：
 *   PORT             监听端口，默认 8080
 *   APP_ID           这个看板前端在公司平台上的 AppID
 *   CAPTAIN_SITE     静态资源发布站点
 *   CAPTAIN_RES_VD   静态资源标识
 *   BW_WEB_VD        页面的访问前缀，例如 /webapp/blender-worker；默认没有前缀
 *   BW_API_BASE      server（Python 服务）的地址，页面在浏览器里直接访问它；见 pages/_document.js
 */
// 和 src/api/config.ts 里的 normalizeBasePath 是同一个规则：以 / 开头、不以 / 结尾
const rawVd = (process.env.BW_WEB_VD || '').trim().replace(/\/+$/, '');
const vd = rawVd && rawVd.charAt(0) !== '/' ? `/${rawVd}` : rawVd;

module.exports = {
    // cdn-start
    // cdn-end
    // vd-start
    vd,
    // vd-end
    main: 'index.html',
    buildId: 'xxx',
    port: process.env.PORT || '8080',
    captainOptions: {
        appid: process.env.APP_ID || '100000000',
        site: process.env.CAPTAIN_SITE || 'ares.i18n',
        resVD: process.env.CAPTAIN_RES_VD || 'blenderworkerconsole',
    },
    openLocalI18nResource: true,
    openI18nResource: true,
    openUBTI18n: true,
    openPolyfillsI18n: true,
    openLibsI18n: true,
    international: true,
    isNotUseServiceWorker: true,
    isAddCrossOrigin: true,
    disableIbuFonts: true,
};
