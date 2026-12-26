import { boardTime, diskLabel, hostLabel, httpUrl, joinCommands, summaryText } from '../../src/lib/board';
import { makeBoard, makeCounts, makeOfflineWorker, makeWorker, sampleBoard } from '../helpers/fixtures';

const GB = 1024 * 1024 * 1024;

describe('顶上的汇总', () => {
    it('数出有几台、几台在线，一共几个任务在渲染、几个在排队', () => {
        expect(summaryText(sampleBoard())).toBe('3 台 blender worker，2 台在线；1 个任务渲染中，1 个排队中。');
    });

    it('把各台的任务数加起来', () => {
        const board = makeBoard({
            workers: [
                makeWorker({ slug: 'a', counts: makeCounts({ running: 1, queue: 3, done: 9 }) }),
                makeWorker({ slug: 'b', counts: makeCounts({ running: 1, queue: 2, paused: 4, failed: 1 }) }),
            ],
        });

        expect(summaryText(board)).toBe('2 台 blender worker，2 台在线；2 个任务渲染中，5 个排队中。');
    });

    it('离线的、读不到任务的不计入任务数', () => {
        const board = makeBoard({
            workers: [
                makeOfflineWorker({ slug: 'a' }),
                makeWorker({ slug: 'b', state: 'error', state_text: '异常', counts: null }),
                makeWorker({ slug: 'c', counts: makeCounts({ running: 1 }) }),
            ],
        });

        expect(summaryText(board)).toBe('3 台 blender worker，2 台在线；1 个任务渲染中，0 个排队中。');
    });

    it('一台也没有时都是 0', () => {
        expect(summaryText(makeBoard())).toBe('0 台 blender worker，0 台在线；0 个任务渲染中，0 个排队中。');
    });
});

describe('时间的基准', () => {
    const receivedAt = Date.parse('2026-12-26T03:45:00Z');

    it('用 server 生成这份数据时它自己的时间', () => {
        expect(boardTime(makeBoard({ server_time: '2026-12-26T02:30:00Z' }), receivedAt)).toBe(Date.parse('2026-12-26T02:30:00Z'));
    });

    it('server 没给时间或者写坏了时，用浏览器收到数据的时刻', () => {
        expect(boardTime(makeBoard({ server_time: '' }), receivedAt)).toBe(receivedAt);
        expect(boardTime(makeBoard({ server_time: 'not a date' }), receivedAt)).toBe(receivedAt);
    });
});

describe('机器的芯片和内存', () => {
    it('两样都知道时都写', () => {
        expect(hostLabel({ hostname: 'render-a', os: 'macOS 14.7.8', chip: 'Apple M2 Ultra', memory_bytes: 192 * GB, cpu_count: 24 })).toBe(
            'Apple M2 Ultra · 192 GB 内存',
        );
    });

    it('只知道一样时只写那一样', () => {
        expect(hostLabel({ hostname: '', os: '', chip: 'Apple M2 Ultra', memory_bytes: null, cpu_count: null })).toBe('Apple M2 Ultra');
        expect(hostLabel({ hostname: '', os: '', chip: '', memory_bytes: 64 * GB, cpu_count: null })).toBe('64.0 GB 内存');
    });

    it('都不知道时为空', () => {
        expect(hostLabel(null)).toBe('');
        expect(hostLabel({ hostname: 'render-a', os: '', chip: '', memory_bytes: null, cpu_count: null })).toBe('');
    });
});

describe('磁盘', () => {
    it('写出还剩多少、一共多少', () => {
        expect(diskLabel(900 * GB, 2048 * GB)).toBe('剩余 900 GB / 共 2.0 TB');
    });

    it('不知道总量时只写剩余', () => {
        expect(diskLabel(900 * GB, null)).toBe('剩余 900 GB');
    });

    it('一点不剩也要写出来', () => {
        expect(diskLabel(0, 2048 * GB)).toBe('剩余 0 B / 共 2.0 TB');
    });

    it('不知道还剩多少时为空', () => {
        expect(diskLabel(null, 2048 * GB)).toBe('');
        expect(diskLabel(null, null)).toBe('');
    });
});

describe('接口给的地址', () => {
    it.each(['http://render.example.internal/w/render-a', 'https://render.example.internal/_native/render-a/', 'HTTP://RENDER.EXAMPLE.INTERNAL/'])(
        '%s 可以做成链接',
        (value) => {
            expect(httpUrl(value)).toBe(value);
        },
    );

    it.each(['', '/w/render-a', 'javascript:alert(1)', ' http://render.example.internal', 'data:text/html,x', 'ftp://render.example.internal/'])(
        '%p 不做成链接',
        (value) => {
            expect(httpUrl(value)).toBe('');
        },
    );
});

describe('接入用的命令', () => {
    it('加入 blender worker：先下载安装脚本，再带着 server 地址、加入口令和名字运行', () => {
        expect(joinCommands('http://render.example.internal').worker).toBe(
            'curl -fsSL http://render.example.internal/_dl/install.sh -o bw-install.sh\n' +
                'BW_SERVER_URL=http://render.example.internal BW_TOKEN=<加入口令> BW_WORKER_NAME=<这台的名字> bash bw-install.sh',
        );
    });

    it('安装 Skill：一行', () => {
        expect(joinCommands('http://render.example.internal').skill).toBe('curl -fsSL http://render.example.internal/_dl/install-skill.sh | bash');
    });

    it('地址用的是看板数据里 server 的地址', () => {
        const commands = joinCommands('https://render.example.internal:8443');

        expect(commands.worker).toContain('curl -fsSL https://render.example.internal:8443/_dl/install.sh ');
        expect(commands.worker).toContain('BW_SERVER_URL=https://render.example.internal:8443 ');
        expect(commands.skill).toContain('https://render.example.internal:8443/_dl/install-skill.sh');
    });
});
