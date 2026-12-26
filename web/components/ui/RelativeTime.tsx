import React from 'react';
import { formatDateTime, formatRelativeTime } from '../../src/lib/format';

interface Props {
    /** ISO 格式的时间 */
    value: string;
    /** 和哪个时刻比（毫秒时间戳） */
    now: number;
}

/** “多久以前”。鼠标停在上面能看到完整的时间。 */
export function RelativeTime({ value, now }: Props) {
    return (
        <time
            dateTime={value}
            title={formatDateTime(value)}
        >
            {formatRelativeTime(value, now)}
        </time>
    );
}
