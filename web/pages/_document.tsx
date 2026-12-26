import { Head, Html, Main, NextScript } from 'next/document';
import { configScript, readRuntimeConfig } from '../src/lib/runtimeConfig';
import { themeCss } from '../src/lib/theme';

/**
 * 每个页面共用的 HTML 外壳：全局样式，以及部署时的配置（server 地址、访问前缀）。
 * 配置怎么交给浏览器见 src/lib/runtimeConfig.ts。
 *
 * 这里读的是运行时的环境变量。前提是页面在每次请求时由服务端渲染，见 pages/index.tsx 里的 getServerSideProps。
 */
export default function BoardDocument() {
    const config = readRuntimeConfig(process.env);
    return (
        <Html lang='zh-CN'>
            <Head>
                <meta
                    name='color-scheme'
                    content='light dark'
                />
                <meta
                    name='format-detection'
                    content='telephone=no'
                />
                <link
                    rel='icon'
                    type='image/svg+xml'
                    href={`${config.basePath}/favicon.svg`}
                />
                <style dangerouslySetInnerHTML={{ __html: themeCss }} />
                <script dangerouslySetInnerHTML={{ __html: configScript(config) }} />
            </Head>
            <body>
                <Main />
                <NextScript />
            </body>
        </Html>
    );
}
