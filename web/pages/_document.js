import Document, { Head, Html, Main, NextScript } from '@ctrip/nfes-next/document';
import * as React from 'react';
import { configScript, readRuntimeConfig } from '../src/lib/runtimeConfig';
import { themeCss } from '../src/lib/theme';

/**
 * 每个页面共用的 HTML 外壳：全局样式，以及部署时的配置（server 地址、访问前缀）。
 * 配置怎么交给浏览器见 src/lib/runtimeConfig.ts。
 */
export default class BoardDocument extends Document {
    render() {
        return (
            <Html lang='zh-CN'>
                <Head>
                    <meta charSet='utf-8' />
                    <meta
                        name='viewport'
                        content='width=device-width, initial-scale=1'
                    />
                    <meta
                        name='color-scheme'
                        content='light dark'
                    />
                    <meta
                        name='format-detection'
                        content='telephone=no'
                    />
                    <style dangerouslySetInnerHTML={{ __html: themeCss }} />
                    <script dangerouslySetInnerHTML={{ __html: configScript(readRuntimeConfig(process.env)) }} />
                </Head>
                <body>
                    <Main />
                    <NextScript />
                </body>
            </Html>
        );
    }
}
