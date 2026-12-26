import React from 'react';
import type { RefusedWorker } from '../../src/api/types';
import { RelativeTime } from '../ui/RelativeTime';
import { Notice } from '../ui/States';
import uiStyles from '../ui/ui.module.css';
import styles from './board.module.css';

interface Props {
    /** server 的配置问题 */
    problems: string[];
    /** 想加入却被 server 拒绝的机器 */
    refused: RefusedWorker[];
    /** “多久以前”和哪个时刻比（毫秒时间戳） */
    now: number;
}

/** 需要人处理的事：server 的配置问题，和被拒绝加入的机器。都没有时什么也不显示。 */
export function Attention({ problems, refused, now }: Props) {
    if (problems.length === 0 && refused.length === 0) {
        return null;
    }
    return (
        <section
            className={styles.attention}
            aria-labelledby='board-attention'
        >
            <h2
                id='board-attention'
                className={uiStyles.srOnly}
            >
                需要留意
            </h2>
            {problems.map((problem, index) => (
                <Notice
                    key={`${index} ${problem}`}
                    tone='error'
                >
                    server 报告：{problem}
                </Notice>
            ))}
            {refused.map((item, index) => (
                <Notice
                    key={`${index} ${item.slug} ${item.remote}`}
                    tone='warn'
                >
                    <p>
                        <strong>{item.name}</strong>（来自 {item.remote || '未知地址'}）想加入，被 server 拒绝了
                        {item.at && (
                            <>
                                （最近一次：
                                <RelativeTime
                                    value={item.at}
                                    now={now}
                                />
                                ）
                            </>
                        )}
                        。
                    </p>
                    <p>{item.reason}</p>
                </Notice>
            ))}
        </section>
    );
}
