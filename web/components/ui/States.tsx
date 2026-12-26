import React from 'react';
import type { ApiError } from '../../src/api/client';
import { Button } from './Button';
import styles from './ui.module.css';

/** 加载中的占位块。读屏软件只读外层的“正在加载”。 */
function Skeleton({ height }: { height: number }) {
    return (
        <span
            className={styles.skeleton}
            style={{ height }}
            aria-hidden='true'
        />
    );
}

export function SkeletonList({ rows, height, label }: { rows: number; height: number; label: string }) {
    const items = [];
    for (let i = 0; i < rows; i += 1) {
        items.push(
            <Skeleton
                key={i}
                height={height}
            />,
        );
    }
    return (
        <div
            className={styles.stack}
            role='status'
            aria-busy='true'
            aria-label={label}
        >
            {items}
        </div>
    );
}

export function EmptyState({ title, children }: { title: string; children: React.ReactNode }) {
    return (
        <div
            className={styles.state}
            role='status'
        >
            <h2 className={styles.stateTitle}>{title}</h2>
            <div className={styles.stateText}>{children}</div>
        </div>
    );
}

interface ErrorStateProps {
    error: ApiError;
    onRetry: () => void;
    /** 点了“重试”，还没回来 */
    retrying: boolean;
    /** 原因下面的补充说明 */
    children?: React.ReactNode;
}

/** 整块内容加载不出来时显示 */
export function ErrorState({ error, onRetry, retrying, children }: ErrorStateProps) {
    return (
        <div
            className={styles.state}
            role='alert'
        >
            <h2 className={styles.stateTitle}>加载失败</h2>
            <p className={styles.stateText}>{error.message}</p>
            {children && <p className={styles.stateText}>{children}</p>}
            <div className={styles.stateActions}>
                <Button
                    icon='refresh'
                    busy={retrying}
                    onClick={onRetry}
                >
                    重试
                </Button>
            </div>
        </div>
    );
}

export type NoticeTone = 'warn' | 'error';

/** 页面里的一条提示，不打断操作。出错的提示会被读屏软件马上读出来。 */
export function Notice({ tone, children, action }: { tone: NoticeTone; children: React.ReactNode; action?: React.ReactNode }) {
    return (
        <div
            className={`${styles.notice} ${styles[`notice_${tone}`]}`}
            role={tone === 'error' ? 'alert' : 'note'}
        >
            <div className={styles.noticeBody}>{children}</div>
            {action}
        </div>
    );
}

interface StaleNoticeProps {
    /** 最近一次刷新失败的原因；刷新正常时为 null，什么也不显示 */
    error: ApiError | null;
    onRetry: () => void;
    /** 点了“重试”，还没回来 */
    retrying: boolean;
}

/** 有旧数据但最近一次刷新失败时，在内容上方提示。数据照常显示，下一次定时刷新就是重试。 */
export function StaleNotice({ error, onRetry, retrying }: StaleNoticeProps) {
    if (!error) {
        return null;
    }
    return (
        <Notice
            tone='error'
            action={
                <Button
                    size='sm'
                    icon='refresh'
                    busy={retrying}
                    onClick={onRetry}
                >
                    重试
                </Button>
            }
        >
            刷新失败，下面显示的是之前的数据，可能已经过时；页面会自动重试。{error.message}
        </Notice>
    );
}
