/**
 * server 的看板接口。只有一个，和 server 的 app/relay/pages.py 里的路由对应。
 */
import { getJson } from './client';
import type { Board } from './types';

/** 只确认页面要逐项展开的那几样都在；每台 blender worker 里面的字段以 server 为准，不逐个检查 */
function isBoard(data: unknown): data is Board {
    if (!data || typeof data !== 'object') {
        return false;
    }
    const board = data as { [key in keyof Board]?: unknown };
    return typeof board.server_url === 'string' && Array.isArray(board.workers) && Array.isArray(board.problems) && Array.isArray(board.refused);
}

/** 看板的全部数据：GET /api/board/v1/board */
export function fetchBoard(signal?: AbortSignal): Promise<Board> {
    return getJson('/board', isBoard, { signal });
}
