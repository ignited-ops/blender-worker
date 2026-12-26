import type { GetServerSideProps } from 'next';
import { BoardPage } from '../components/board/BoardPage';

/** 唯一的页面：看板 */
export default function BoardRoute() {
    return <BoardPage />;
}

/**
 * 让这一页在每次请求时由服务端渲染，而不是在构建时生成一份固定的 HTML。
 *
 * 页面外壳（pages/_document.tsx）要把运行时的环境变量 BW_API_BASE 写进页面。有了这个函数，
 * 改完环境变量重启即可生效，不需要重新构建。它本身不取任何数据：看板数据由浏览器直接向 server 读取。
 */
export const getServerSideProps: GetServerSideProps = async () => ({ props: {} });
