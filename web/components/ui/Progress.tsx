import React from 'react';
import type { JobGroup } from '../../src/api/types';
import { formatPercent } from '../../src/lib/format';
import styles from './ui.module.css';

interface Props {
    /** 0 到 1 */
    value: number;
    tone: JobGroup;
    /** 读屏软件读到的名字，例如“片头_v3 的进度” */
    label: string;
    /** 百分比后面的补充文字，例如“12 / 40 步” */
    detail?: string;
}

/** 进度条，后面写着百分比和补充文字 */
export function Progress({ value, tone, label, detail }: Props) {
    const percent = formatPercent(value);
    return (
        <div className={`${styles.progress} ${styles[`progress_${tone}`]}`}>
            <div
                className={styles.progressTrack}
                role='progressbar'
                aria-label={label}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={parseInt(percent, 10)}
                aria-valuetext={detail ? `${percent}，${detail}` : percent}
            >
                <div
                    className={styles.progressBar}
                    style={{ width: percent }}
                />
            </div>
            {/* 进度条本身已经把这些读给读屏软件了，这里只给眼睛看 */}
            <span
                className={styles.progressText}
                aria-hidden='true'
            >
                <span className={styles.progressPercent}>{percent}</span>
                {detail && <span>{detail}</span>}
            </span>
        </div>
    );
}
