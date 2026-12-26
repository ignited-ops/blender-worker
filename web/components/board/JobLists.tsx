import React from 'react';
import type { JobView, WorkerView } from '../../src/api/types';
import { httpUrl } from '../../src/lib/board';
import { stepsLabel } from '../../src/lib/format';
import { StatusBadge } from '../ui/Badge';
import { ExternalLink } from '../ui/ExternalLink';
import { Progress } from '../ui/Progress';
import { RelativeTime } from '../ui/RelativeTime';
import uiStyles from '../ui/ui.module.css';
import styles from './board.module.css';

/** 一台上还没结束的任务先显示这么多个（在渲染的排在最前面），其余的收起来，点开才显示：排队很长时卡片不会被撑得很高 */
const VISIBLE_JOBS = 6;

/** 任务名。点开是这个任务在 Flamenco 界面里的页面。 */
function JobName({ job }: { job: JobView }) {
    const href = httpUrl(job.flamenco_url);
    if (!href) {
        return <span className={styles.jobName}>{job.name}</span>;
    }
    return (
        <ExternalLink
            className={`${styles.jobName} ${styles.jobLink}`}
            href={href}
        >
            {job.name}
        </ExternalLink>
    );
}

/** 还没结束的任务：状态、进度条、谁提交的、渲染哪些帧 */
function ActiveJob({ job }: { job: JobView }) {
    return (
        <li className={styles.job}>
            <div className={styles.jobTop}>
                <JobName job={job} />
                <StatusBadge
                    status={job.status}
                    group={job.group}
                />
            </div>
            <Progress
                value={job.progress}
                tone={job.group}
                label={`${job.name} 的进度`}
                detail={stepsLabel(job.steps_completed, job.steps_total)}
            />
            {(job.submitter || job.frames) && (
                <p className={styles.jobMeta}>
                    {job.submitter && <span>提交人：{job.submitter}</span>}
                    {job.frames && <span>帧：{job.frames}</span>}
                </p>
            )}
        </li>
    );
}

/** 已经结束的任务：结果怎么样、什么时候结束的、结果在哪里 */
function RecentJob({ job, now }: { job: JobView; now: number }) {
    const results = httpUrl(job.results_url);
    const ended = job.updated || job.created;
    return (
        <li className={styles.recent}>
            <JobName job={job} />
            <span className={styles.recentSide}>
                <StatusBadge
                    status={job.status}
                    group={job.group}
                />
                {ended && (
                    <RelativeTime
                        value={ended}
                        now={now}
                    />
                )}
                {results && (
                    <ExternalLink href={results}>
                        <span className={uiStyles.srOnly}>{job.name} 的</span>
                        结果
                    </ExternalLink>
                )}
            </span>
        </li>
    );
}

interface Props {
    worker: WorkerView;
    /** “多久以前”和哪个时刻比（毫秒时间戳） */
    now: number;
}

/** 一台 blender worker 上的任务：还没结束的带进度，最近结束的列出结果 */
export function JobLists({ worker, now }: Props) {
    if (!worker.online) {
        return (
            <p className={styles.quiet}>
                离线
                {worker.last_seen && (
                    <>
                        ，最后在线：
                        <RelativeTime
                            value={worker.last_seen}
                            now={now}
                        />
                    </>
                )}
            </p>
        );
    }
    if (!worker.counts) {
        // 在线，但这台的任务没有读到。原因写在上面的提示里，这里不能说成“没有任务”
        return <p className={styles.quiet}>现在读不到这台的任务。</p>;
    }
    if (worker.jobs.length === 0 && worker.recent.length === 0) {
        return <p className={styles.quiet}>没有任务</p>;
    }
    const activeId = `worker-${worker.slug}-active`;
    const recentId = `worker-${worker.slug}-recent`;
    const more = worker.jobs.slice(VISIBLE_JOBS);
    return (
        <>
            {worker.jobs.length > 0 && (
                <section aria-labelledby={activeId}>
                    <h3
                        id={activeId}
                        className={styles.listTitle}
                    >
                        当前任务
                    </h3>
                    <ul role='list'>
                        {worker.jobs.slice(0, VISIBLE_JOBS).map((job) => (
                            <ActiveJob
                                key={job.id}
                                job={job}
                            />
                        ))}
                    </ul>
                    {more.length > 0 && (
                        <details>
                            <summary className={styles.more}>另有 {more.length} 个任务</summary>
                            <ul role='list'>
                                {more.map((job) => (
                                    <ActiveJob
                                        key={job.id}
                                        job={job}
                                    />
                                ))}
                            </ul>
                        </details>
                    )}
                </section>
            )}
            {worker.recent.length > 0 && (
                <section aria-labelledby={recentId}>
                    <h3
                        id={recentId}
                        className={styles.listTitle}
                    >
                        最近结束
                    </h3>
                    <ul role='list'>
                        {worker.recent.map((job) => (
                            <RecentJob
                                key={job.id}
                                job={job}
                                now={now}
                            />
                        ))}
                    </ul>
                </section>
            )}
        </>
    );
}
