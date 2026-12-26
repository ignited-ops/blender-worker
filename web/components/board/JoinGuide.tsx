import React from 'react';
import { joinCommands } from '../../src/lib/board';
import { CopyField } from '../ui/CopyField';
import styles from './board.module.css';

/** 怎么接入：把一台机器装成 blender worker，以及让 agent worker 能提交渲染。命令里的地址按 server 的地址填好。 */
export function JoinGuide({ serverUrl }: { serverUrl: string }) {
    const commands = joinCommands(serverUrl);
    return (
        <div className={styles.guide}>
            <section
                className={styles.guideItem}
                aria-labelledby='join-worker'
            >
                <h3
                    id='join-worker'
                    className={styles.listTitle}
                >
                    加入一台 blender worker
                </h3>
                <p>
                    在渲染用的机器上先装好 Blender 和 FFmpeg，再运行下面两行。运行前把 <code>&lt;加入口令&gt;</code> 换成 server 上配置的 <code>BW_TOKEN</code>
                    （向部署 server 的人要），把 <code>&lt;这台的名字&gt;</code> 换成给这台机器起的名字（不能和别的机器重名）。装好后它的 daemon 会连上
                    server，这台机器就自动出现在看板上。
                </p>
                <CopyField
                    label='加入 blender worker 的命令'
                    value={commands.worker}
                    showLabel={false}
                />
            </section>
            <section
                className={styles.guideItem}
                aria-labelledby='join-skill'
            >
                <h3
                    id='join-skill'
                    className={styles.listTitle}
                >
                    让 agent worker 提交渲染
                </h3>
                <p>在 agent worker 上运行下面这一行装好 Skill，之后直接对 agent 说“把这个工程渲染一下”。</p>
                <CopyField
                    label='安装 Skill 的命令'
                    value={commands.skill}
                    showLabel={false}
                />
            </section>
        </div>
    );
}
