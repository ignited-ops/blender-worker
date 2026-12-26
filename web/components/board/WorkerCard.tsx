import React from 'react';
import type { WorkerState, WorkerView } from '../../src/api/types';
import { diskLabel, hostLabel, httpUrl } from '../../src/lib/board';
import { Badge, BadgeTone } from '../ui/Badge';
import { LinkButton } from '../ui/Button';
import { CopyField } from '../ui/CopyField';
import { RelativeTime } from '../ui/RelativeTime';
import { Notice } from '../ui/States';
import uiStyles from '../ui/ui.module.css';
import { JobLists } from './JobLists';
import styles from './board.module.css';

/** 状态用什么颜色。颜色只是辅助：状态标记上总写着 server 给的文字。 */
function stateTone(state: WorkerState): BadgeTone {
    switch (state) {
        case 'error':
            return 'failed';
        case 'rendering':
            return 'running';
        case 'waiting':
            return 'queue';
        case 'idle':
            return 'done';
        default:
            return 'neutral';
    }
}

interface Fact {
    label: string;
    value: React.ReactNode;
}

/** 这台机器的情况。只列知道的：离线的、还没检测完的项目不占位置。 */
function listFacts(worker: WorkerView, now: number): Fact[] {
    const facts: Fact[] = [
        { label: 'Blender', value: worker.blender_version },
        { label: '渲染设备', value: worker.render_device },
        { label: '主机', value: hostLabel(worker.host) },
        { label: '磁盘', value: diskLabel(worker.disk_free_bytes, worker.disk_total_bytes) },
    ].filter((fact) => fact.value);
    if (worker.online && worker.connected_since) {
        facts.push({
            label: '连上 server',
            value: (
                <RelativeTime
                    value={worker.connected_since}
                    now={now}
                />
            ),
        });
    }
    return facts;
}

/** 去 server 上这台 blender worker 的页面。名字只读给读屏软件，用来区分各台上同名的链接。 */
function WorkerLink({ worker, href, children }: { worker: WorkerView; href: string; children: string }) {
    const safe = httpUrl(href);
    if (!safe) {
        return null;
    }
    return (
        <LinkButton
            size='sm'
            icon='external'
            href={safe}
        >
            <span className={uiStyles.srOnly}>{worker.name} 的</span>
            {children}
        </LinkButton>
    );
}

interface Props {
    worker: WorkerView;
    /** “多久以前”和哪个时刻比（毫秒时间戳） */
    now: number;
}

/** 一台 blender worker：状态、机器情况、提交地址，以及它的任务和进度 */
export function WorkerCard({ worker, now }: Props) {
    const titleId = `worker-${worker.slug}`;
    const facts = listFacts(worker, now);
    return (
        <article
            className={uiStyles.card}
            aria-labelledby={titleId}
        >
            <header className={uiStyles.cardHeader}>
                <div className={styles.heading}>
                    <h2
                        id={titleId}
                        className={styles.name}
                    >
                        {worker.name}
                    </h2>
                    {worker.slug !== worker.name && (
                        <span className={styles.slug}>
                            <span className={uiStyles.srOnly}>地址名：</span>
                            {worker.slug}
                        </span>
                    )}
                    <Badge
                        tone={stateTone(worker.state)}
                        plain={!worker.online}
                    >
                        {worker.state_text}
                    </Badge>
                </div>
                {/* 这两个页面都在那台机器上，离线时打不开，所以不给链接 */}
                {worker.online && (
                    <div className={styles.links}>
                        <WorkerLink
                            worker={worker}
                            href={worker.urls.flamenco}
                        >
                            Flamenco 界面
                        </WorkerLink>
                        <WorkerLink
                            worker={worker}
                            href={worker.urls.renders}
                        >
                            渲染结果
                        </WorkerLink>
                    </div>
                )}
            </header>
            <div className={styles.body}>
                {worker.message && (
                    <Notice tone='error'>
                        <span className={uiStyles.srOnly}>{worker.name}：</span>
                        {worker.message}
                    </Notice>
                )}
                {facts.length > 0 && (
                    <dl className={styles.facts}>
                        {facts.map((fact) => (
                            <div
                                key={fact.label}
                                className={styles.fact}
                            >
                                <dt>{fact.label}</dt>
                                <dd>{fact.value}</dd>
                            </div>
                        ))}
                    </dl>
                )}
                <CopyField
                    label='提交地址（填进 Blender 里 Flamenco 插件的 Manager URL）'
                    copyLabel={`复制 ${worker.name} 的提交地址`}
                    value={worker.urls.submit}
                />
                <JobLists
                    worker={worker}
                    now={now}
                />
            </div>
        </article>
    );
}
