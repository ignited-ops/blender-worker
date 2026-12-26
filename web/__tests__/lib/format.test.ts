import { formatBytes, formatDateTime, formatPercent, formatRelativeTime, statusLabel, stepsLabel } from '../../src/lib/format';

describe('任务状态的中文说法', () => {
    it.each([
        ['under-construction', '准备中'],
        ['queued', '排队中'],
        ['requeueing', '重新排队'],
        ['active', '渲染中'],
        ['pause-requested', '正在暂停'],
        ['paused', '已暂停'],
        ['cancel-requested', '正在取消'],
        ['canceled', '已取消'],
        ['completed', '已完成'],
        ['failed', '失败'],
    ])('%s → %s', (status, label) => {
        expect(statusLabel(status)).toBe(label);
    });

    it('不认识的状态原样显示，空的显示“未知”', () => {
        expect(statusLabel('brand-new-status')).toBe('brand-new-status');
        expect(statusLabel('')).toBe('未知');
    });

    it('状态的名字碰巧和对象自带的属性重名时，也原样显示', () => {
        expect(statusLabel('constructor')).toBe('constructor');
        expect(statusLabel('toString')).toBe('toString');
    });
});

describe('formatBytes', () => {
    it.each([
        [0, '0 B'],
        [1023, '1023 B'],
        [1024, '1.0 KB'],
        [1536, '1.5 KB'],
        [150 * 1024 * 1024, '150 MB'],
        [12.34 * 1024 * 1024 * 1024, '12.3 GB'],
        [192 * 1024 * 1024 * 1024, '192 GB'],
        [3 * 1024 * 1024 * 1024 * 1024, '3.0 TB'],
        [5000 * 1024 * 1024 * 1024 * 1024, '5000 TB'],
    ])('%p → %s', (bytes, text) => {
        expect(formatBytes(bytes)).toBe(text);
    });

    it('没有数值时显示占位', () => {
        expect(formatBytes(null)).toBe('—');
        expect(formatBytes(undefined)).toBe('—');
        expect(formatBytes(NaN)).toBe('—');
    });
});

describe('formatPercent', () => {
    it.each([
        [0, '0%'],
        [0.004, '0%'],
        [0.006, '1%'],
        [0.168, '17%'],
        [0.29, '29%'],
        [0.3, '30%'],
        [0.57, '57%'],
        [0.994, '99%'],
        [1, '100%'],
    ])('%p → %s', (progress, text) => {
        expect(formatPercent(progress)).toBe(text);
    });

    it('没全部完成就不显示 100%', () => {
        expect(formatPercent(0.995)).toBe('99%');
        expect(formatPercent(0.999)).toBe('99%');
        expect(formatPercent(0.9999999)).toBe('99%');
    });

    it('超出范围或不是数字时不出错', () => {
        expect(formatPercent(-1)).toBe('0%');
        expect(formatPercent(7)).toBe('100%');
        expect(formatPercent(NaN)).toBe('0%');
    });
});

describe('stepsLabel', () => {
    it('写成“完成的 / 一共 步”', () => {
        expect(stepsLabel(12, 40)).toBe('12 / 40 步');
        expect(stepsLabel(0, 40)).toBe('0 / 40 步');
    });

    it('Flamenco 还没统计出步数时不写', () => {
        expect(stepsLabel(0, 0)).toBe('');
    });
});

describe('时间', () => {
    const now = Date.parse('2026-12-26T02:30:00Z');

    it.each([
        ['2026-12-26T02:29:55Z', '刚刚'],
        ['2026-12-26T02:29:50Z', '10 秒前'],
        ['2026-12-26T02:29:30Z', '30 秒前'],
        ['2026-12-26T02:29:00Z', '1 分钟前'],
        ['2026-12-26T02:15:00Z', '15 分钟前'],
        ['2026-12-25T23:30:00Z', '3 小时前'],
        ['2026-12-23T02:30:00Z', '3 天前'],
    ])('%s 是 %s', (value, text) => {
        expect(formatRelativeTime(value, now)).toBe(text);
    });

    it('接口里带微秒和时区的写法也认得', () => {
        expect(formatRelativeTime('2026-12-26T02:28:00.123456+00:00', now)).toBe('2 分钟前');
        expect(formatRelativeTime('2026-12-26T10:28:00+08:00', now)).toBe('2 分钟前');
    });

    it('超过 30 天的显示日期（按本地时区）', () => {
        const value = new Date(2026, 9, 1, 12, 0, 0).toISOString();
        expect(formatRelativeTime(value, now)).toBe('2026-10-01');
    });

    it('时钟有偏差、时间在未来时不显示负数', () => {
        expect(formatRelativeTime('2026-12-26T02:35:00Z', now)).toBe('刚刚');
    });

    it('没有时间或写坏了时显示占位', () => {
        expect(formatRelativeTime('', now)).toBe('—');
        expect(formatRelativeTime('not a date', now)).toBe('—');
        expect(formatDateTime('')).toBe('—');
        expect(formatDateTime('not a date')).toBe('—');
    });

    it('完整时间按本地时区显示到秒', () => {
        const value = new Date(2026, 11, 25, 9, 5, 7).toISOString();
        expect(formatDateTime(value)).toBe('2026-12-25 09:05:07');
    });
});
