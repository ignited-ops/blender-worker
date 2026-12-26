import React from 'react';
import type { JobGroup } from '../../src/api/types';
import { statusLabel } from '../../src/lib/format';
import styles from './ui.module.css';

export type BadgeTone = JobGroup | 'neutral';

/** 状态标记。颜色之外总有文字；plain 表示不带文字前面的小圆点。 */
export function Badge({ tone, plain, children }: { tone: BadgeTone; plain?: boolean; children: React.ReactNode }) {
    return <span className={`${styles.badge} ${styles[`badge_${tone}`]}${plain ? ` ${styles.badge_plain}` : ''}`}>{children}</span>;
}

/** 任务的状态：文字是 Flamenco 的具体状态，颜色按任务所在的组 */
export function StatusBadge({ status, group }: { status: string; group: JobGroup }) {
    return <Badge tone={group}>{statusLabel(status)}</Badge>;
}
