import type { AppProps } from 'next/app';
import Head from 'next/head';

/** 每个页面共用的外层。全局样式不在这里引入：它内联在 HTML 外壳里，见 pages/_document.tsx。 */
export default function BoardApp({ Component, pageProps }: AppProps) {
    return (
        <>
            <Head>
                <meta
                    name='viewport'
                    content='width=device-width, initial-scale=1'
                />
            </Head>
            <Component {...pageProps} />
        </>
    );
}
