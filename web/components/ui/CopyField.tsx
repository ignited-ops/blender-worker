import React, { useEffect, useRef, useState } from 'react';
import { copyText } from '../../src/lib/clipboard';
import { Button } from './Button';
import styles from './ui.module.css';

interface Props {
    /** 这段文字是什么，例如“安装命令”。读屏软件和按钮提示都会用到。 */
    label: string;
    value: string;
    /** 在上方显示 label；为 false 时 label 只给读屏软件 */
    showLabel?: boolean;
    /** “复制”按钮读给读屏软件的名字。页面上有好几段标签相同的文字时用它区分；不给就是“复制” + label。 */
    copyLabel?: string;
}

/** 一段可以一键复制的文字：地址、命令 */
export function CopyField({ label, value, showLabel = true, copyLabel }: Props) {
    const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
    const timer = useRef(0);

    useEffect(() => () => window.clearTimeout(timer.current), []);

    const onCopy = async () => {
        const ok = await copyText(value);
        setState(ok ? 'copied' : 'failed');
        window.clearTimeout(timer.current);
        timer.current = window.setTimeout(() => setState('idle'), 2500);
    };

    return (
        <div className={styles.field}>
            <span className={showLabel ? styles.label : styles.srOnly}>{label}</span>
            <div className={styles.copy}>
                <pre className={styles.copyValue}>{value}</pre>
                <Button
                    size='sm'
                    variant='ghost'
                    className={styles.copyButton}
                    icon={state === 'copied' ? 'check' : 'copy'}
                    onClick={onCopy}
                    aria-label={copyLabel || `复制${label}`}
                >
                    {state === 'copied' ? '已复制' : '复制'}
                </Button>
            </div>
            {/* 复制的结果读给读屏软件：按钮的名字是固定的，光看按钮听不出“已复制” */}
            <span
                className={state === 'failed' ? styles.fieldError : styles.srOnly}
                role='status'
            >
                {state === 'failed' && '浏览器不让自动复制，请手动选中上面的文字复制。'}
                {state === 'copied' && '已复制'}
            </span>
        </div>
    );
}
