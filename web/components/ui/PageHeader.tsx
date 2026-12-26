import React, { useEffect, useState } from 'react';
import { Button } from './Button';
import { RelativeTime } from './RelativeTime';
import styles from './ui.module.css';

interface Props {
    title: string;
    sub?: React.ReactNode;
    children?: React.ReactNode;
}

export function PageHeader({ title, sub, children }: Props) {
    return (
        <div className={styles.pageHeader}>
            <div>
                <h1 className={styles.pageTitle}>{title}</h1>
                {sub && <p className={styles.pageSub}>{sub}</p>}
            </div>
            {children && <div className={styles.pageActions}>{children}</div>}
        </div>
    );
}

interface RefreshControlProps {
    /** 数据是什么时候更新的（毫秒时间戳）；还没有数据时为 null */
    updatedAt: number | null;
    refreshing: boolean;
    onRefresh: () => void;
}

/** “刷新”按钮，旁边写着数据是多久前更新的 */
export function RefreshControl({ updatedAt, refreshing, onRefresh }: RefreshControlProps) {
    const [now, setNow] = useState(() => Date.now());
    useEffect(() => {
        const timer = window.setInterval(() => setNow(Date.now()), 5000);
        return () => window.clearInterval(timer);
    }, []);
    return (
        <>
            {updatedAt !== null && (
                <span className={styles.muted}>
                    <RelativeTime
                        value={new Date(updatedAt).toISOString()}
                        now={Math.max(now, updatedAt)}
                    />
                    更新
                </span>
            )}
            <Button
                icon='refresh'
                busy={refreshing}
                onClick={onRefresh}
            >
                刷新
            </Button>
        </>
    );
}
