import { getApiBase, normalizeApiBase, normalizeBasePath } from '../../src/api/config';
import { configScript, readRuntimeConfig } from '../../src/lib/runtimeConfig';

describe('server 地址', () => {
    it('去掉首尾空格和结尾的斜杠', () => {
        expect(normalizeApiBase('  http://render.example.internal:8080// ')).toBe('http://render.example.internal:8080');
    });

    it('浏览器里用部署时写进页面的地址', () => {
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal/' };

        expect(getApiBase()).toBe('http://render.example.internal');
    });

    it('什么都没配置时为空，表示和页面同一个地址', () => {
        expect(getApiBase()).toBe('');

        window.__BW_CONFIG__ = {};
        expect(getApiBase()).toBe('');
    });

    it('只看部署时的配置，不读浏览器的本地存储', () => {
        const read = jest.spyOn(Storage.prototype, 'getItem');
        window.__BW_CONFIG__ = { apiBase: 'http://render.example.internal' };

        expect(getApiBase()).toBe('http://render.example.internal');

        expect(read).not.toHaveBeenCalled();
        read.mockRestore();
    });
});

describe('访问前缀', () => {
    it.each([
        [undefined, ''],
        ['', ''],
        ['/', ''],
        ['/webapp/blender-worker/', '/webapp/blender-worker'],
        ['webapp/board', '/webapp/board'],
        ['  /board  ', '/board'],
    ])('把 %p 规范成 %p', (value, expected) => {
        expect(normalizeBasePath(value)).toBe(expected);
    });
});

describe('部署时的配置写进页面', () => {
    it('从环境变量读 server 地址和访问前缀', () => {
        expect(readRuntimeConfig({ BW_API_BASE: ' http://render.example.internal/ ', BW_WEB_VD: 'webapp/board/' })).toEqual({
            apiBase: 'http://render.example.internal',
            basePath: '/webapp/board',
        });
    });

    it('没配置时都是空的', () => {
        expect(readRuntimeConfig({})).toEqual({ apiBase: '', basePath: '' });
    });

    it('别的环境变量不会被带进页面', () => {
        expect(readRuntimeConfig({ BW_API_BASE: 'http://render.example.internal', BW_TOKEN: 'secret', APP_ID: '100000000' })).toEqual({
            apiBase: 'http://render.example.internal',
            basePath: '',
        });
    });

    it('生成的脚本就是给 window.__BW_CONFIG__ 赋值，值和配置一样', () => {
        const config = { apiBase: 'http://render.example.internal', basePath: '/board' };

        const script = configScript(config);

        const match = /^window\.__BW_CONFIG__=(.*);$/.exec(script);
        expect(match).not.toBeNull();
        expect(JSON.parse((match as RegExpExecArray)[1])).toEqual(config);
    });

    it('页面里的这段脚本执行之后，浏览器里读到的就是配置的 server 地址', () => {
        const element = document.createElement('script');
        element.textContent = configScript(readRuntimeConfig({ BW_API_BASE: 'http://render.example.internal/' }));

        document.head.appendChild(element);

        expect(getApiBase()).toBe('http://render.example.internal');
        document.head.removeChild(element);
    });

    it('配置里的内容不能提前结束 script 标签', () => {
        const script = configScript({ apiBase: 'http://x.test/</script><script>alert(1)</script>', basePath: '' });

        expect(script).not.toContain('<');
        expect(script).toContain('\\u003c/script>');
        const match = /^window\.__BW_CONFIG__=(.*);$/.exec(script) as RegExpExecArray;
        expect(JSON.parse(match[1]).apiBase).toBe('http://x.test/</script><script>alert(1)</script>');
    });
});
