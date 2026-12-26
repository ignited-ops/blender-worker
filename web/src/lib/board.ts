/** 看板用到的纯逻辑：顶上的汇总、时间的基准、机器和磁盘的说法、接入用的命令。 */
import type { Board, WorkerHost } from '../api/types';
import { formatBytes } from './format';

/**
 * 页面顶上的那一句汇总：有几台 blender worker、几台在线，一共有几个任务在渲染、几个在排队。
 * 离线的、读不到任务的 blender worker 没有任务数，不计入。
 */
export function summaryText(board: Board): string {
    let online = 0;
    let running = 0;
    let queued = 0;
    board.workers.forEach((worker) => {
        if (worker.online) {
            online += 1;
        }
        if (worker.counts) {
            running += worker.counts.running;
            queued += worker.counts.queue;
        }
    });
    return `${board.workers.length} 台 blender worker，${online} 台在线；${running} 个任务渲染中，${queued} 个排队中。`;
}

/**
 * 这份数据里的时间（最后在线、任务什么时候结束……）算“多久以前”时，和哪个时刻比（毫秒时间戳）。
 * 用的是 server 生成这份数据时它自己的时间：两头都是 server 记的，看的人电脑上的时间不准也不会算错。
 * server 没给时间时退回到 receivedAt，也就是浏览器收到这份数据的时刻。
 */
export function boardTime(board: Board, receivedAt: number): number {
    const time = Date.parse(board.server_time);
    return isNaN(time) ? receivedAt : time;
}

/** 机器的芯片和内存，例如“Apple M2 Ultra · 192 GB 内存”。都不知道时返回空字符串。 */
export function hostLabel(host: WorkerHost | null): string {
    if (!host) {
        return '';
    }
    return [host.chip, host.memory_bytes ? `${formatBytes(host.memory_bytes)} 内存` : ''].filter(Boolean).join(' · ');
}

/** 磁盘还剩多少，例如“剩余 900 GB / 共 2.0 TB”。不知道时返回空字符串。 */
export function diskLabel(freeBytes: number | null, totalBytes: number | null): string {
    if (freeBytes === null) {
        return '';
    }
    return `剩余 ${formatBytes(freeBytes)}${totalBytes ? ` / 共 ${formatBytes(totalBytes)}` : ''}`;
}

/**
 * 接口给的地址只有是 http(s) 时才做成链接，否则返回空字符串（当作没有地址）。
 * 这些地址会原样放进链接里，不能让别的写法（比如 javascript:）混进来。
 */
export function httpUrl(value: string): string {
    return /^https?:\/\//i.test(value) ? value : '';
}

export interface JoinCommands {
    /** 在渲染用的机器上运行：把它装成一台 blender worker */
    worker: string;
    /** 在 agent worker 上运行：给 agent 装上提交渲染的 Skill */
    skill: string;
}

/** 接入用的命令。serverUrl 是看板数据里的 server_url，也就是大家访问 server 用的地址。 */
export function joinCommands(serverUrl: string): JoinCommands {
    return {
        worker:
            `curl -fsSL ${serverUrl}/_dl/install.sh -o bw-install.sh\n` +
            `BW_SERVER_URL=${serverUrl} BW_TOKEN=<加入口令> BW_WORKER_NAME=<这台的名字> bash bw-install.sh`,
        skill: `curl -fsSL ${serverUrl}/_dl/install-skill.sh | bash`,
    };
}
