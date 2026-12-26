/** 把接口里的状态、字节数、进度和时间写成给人看的文字。 */

/** Flamenco 的任务状态 → 中文 */
const STATUS_LABELS: { [status: string]: string } = {
    'under-construction': '准备中',
    queued: '排队中',
    requeueing: '重新排队',
    active: '渲染中',
    'pause-requested': '正在暂停',
    paused: '已暂停',
    'cancel-requested': '正在取消',
    canceled: '已取消',
    completed: '已完成',
    failed: '失败',
};

/** 不认识的状态原样显示，这样 Flamenco 以后多出新状态时也看得到 */
export function statusLabel(status: string): string {
    if (Object.prototype.hasOwnProperty.call(STATUS_LABELS, status)) {
        return STATUS_LABELS[status];
    }
    return status || '未知';
}

export function formatBytes(bytes: number | null | undefined): string {
    if (bytes === null || bytes === undefined || isNaN(bytes)) {
        return '—';
    }
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    let value = bytes;
    let unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
        value /= 1024;
        unit += 1;
    }
    const digits = unit === 0 || value >= 100 ? 0 : 1;
    return `${value.toFixed(digits)} ${units[unit]}`;
}

/**
 * 进度条旁边的步数，例如“12 / 40 步”。
 * Flamenco 还没统计出步数时（刚提交，或者一步都没开始就失败了）返回空字符串，不写“0 / 0 步”。
 */
export function stepsLabel(completed: number, total: number): string {
    return total > 0 ? `${completed} / ${total} 步` : '';
}

/** 进度显示成四舍五入的整数百分比（和 server 自带的状态页一致）；没全部完成时最多显示 99% */
export function formatPercent(progress: number): string {
    const clamped = Math.max(0, Math.min(1, progress || 0));
    return `${clamped >= 1 ? 100 : Math.min(99, Math.round(clamped * 100))}%`;
}

/** 接口里的时间是 ISO 格式的字符串。空的、写坏了的返回 null。 */
function toMillis(value: string): number | null {
    const millis = value ? Date.parse(value) : NaN;
    return isNaN(millis) ? null : millis;
}

function pad(value: number): string {
    return value < 10 ? `0${value}` : String(value);
}

/** 完整的时间，按看的人所在的时区显示到秒 */
export function formatDateTime(value: string): string {
    const millis = toMillis(value);
    if (millis === null) {
        return '—';
    }
    const d = new Date(millis);
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

/** “多久以前”。now 是用来比较的时刻（毫秒时间戳）。 */
export function formatRelativeTime(value: string, now: number): string {
    const millis = toMillis(value);
    if (millis === null) {
        return '—';
    }
    const seconds = Math.max(0, Math.round((now - millis) / 1000));
    if (seconds < 10) {
        return '刚刚';
    }
    if (seconds < 60) {
        return `${seconds} 秒前`;
    }
    if (seconds < 3600) {
        return `${Math.floor(seconds / 60)} 分钟前`;
    }
    if (seconds < 86400) {
        return `${Math.floor(seconds / 3600)} 小时前`;
    }
    if (seconds < 86400 * 30) {
        return `${Math.floor(seconds / 86400)} 天前`;
    }
    return formatDateTime(value).slice(0, 10);
}
