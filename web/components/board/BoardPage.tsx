import Head from '@ctrip/nfes-next/head';
import React from 'react';
import { fetchBoard } from '../../src/api';
import type { Board } from '../../src/api/types';
import { usePolling } from '../../src/hooks/usePolling';
import { boardTime, summaryText } from '../../src/lib/board';
import { PageHeader, RefreshControl } from '../ui/PageHeader';
import { EmptyState, ErrorState, SkeletonList, StaleNotice } from '../ui/States';
import uiStyles from '../ui/ui.module.css';
import { Attention } from './Attention';
import { JoinGuide } from './JoinGuide';
import { WorkerCard } from './WorkerCard';
import styles from './board.module.css';

const TITLE = 'Blender 渲染看板';

/** 每 5 秒自动刷新一次；页面在后台时暂停，切回来马上刷新（见 usePolling） */
const REFRESH_INTERVAL_MS = 5000;

interface ContentProps {
    board: Board;
    /** 数据里的“多久以前”都和这个时刻比（毫秒时间戳），见 boardTime */
    now: number;
}

function BoardContent({ board, now }: ContentProps) {
    return (
        <>
            <Attention
                problems={board.problems}
                refused={board.refused}
                now={now}
            />
            {board.workers.length === 0 ? (
                <>
                    <EmptyState title='还没有 blender worker 连上来'>
                        {board.settling && <p>server 刚启动，各台 blender worker 的 daemon 正在重新连上来，稍等一会儿它们就会出现。</p>}
                        <p>机器不用在这里登记：在渲染用的机器上运行下面的安装命令，它的 daemon 连上 server 后，这台机器就自动出现在这里。</p>
                    </EmptyState>
                    <div className={uiStyles.card}>
                        <JoinGuide serverUrl={board.server_url} />
                    </div>
                </>
            ) : (
                <>
                    <div className={styles.workers}>
                        {board.workers.map((worker) => (
                            <WorkerCard
                                key={worker.slug}
                                worker={worker}
                                now={now}
                            />
                        ))}
                    </div>
                    <details className={uiStyles.card}>
                        <summary className={styles.joinSummary}>
                            <h2 className={styles.joinTitle}>如何接入</h2>
                        </summary>
                        <JoinGuide serverUrl={board.server_url} />
                    </details>
                </>
            )}
        </>
    );
}

/** 看板：每台 blender worker 是否在线、它的任务和进度。只读，页面上没有任何会改动数据的操作。 */
export function BoardPage() {
    const state = usePolling(fetchBoard, REFRESH_INTERVAL_MS);
    const board = state.data;

    let body: React.ReactNode;
    if (board && state.updatedAt !== null) {
        body = (
            <BoardContent
                board={board}
                now={boardTime(board, state.updatedAt)}
            />
        );
    } else if (state.error) {
        body = (
            <ErrorState
                error={state.error}
                onRetry={state.refresh}
                retrying={state.refreshing}
            >
                页面每 {REFRESH_INTERVAL_MS / 1000} 秒会自动再试一次。
            </ErrorState>
        );
    } else {
        body = (
            <SkeletonList
                rows={3}
                height={120}
                label='正在加载看板'
            />
        );
    }

    return (
        <div className={styles.page}>
            <Head>
                <title>{TITLE}</title>
            </Head>
            <header>
                <PageHeader
                    title={TITLE}
                    sub={board && board.workers.length > 0 ? summaryText(board) : undefined}
                >
                    <RefreshControl
                        updatedAt={state.updatedAt}
                        refreshing={state.refreshing}
                        onRefresh={state.refresh}
                    />
                </PageHeader>
            </header>
            <main className={styles.content}>
                {board && (
                    <StaleNotice
                        error={state.error}
                        onRetry={state.refresh}
                        retrying={state.refreshing}
                    />
                )}
                {body}
            </main>
        </div>
    );
}
