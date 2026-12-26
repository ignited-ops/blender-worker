import React from 'react';
import styles from './ui.module.css';

/**
 * 去 server 上的页面（Flamenco 界面、渲染结果）的链接。
 * 在新标签页打开，看板留在原处继续刷新；读屏软件会读到“在新标签页打开”。
 */
export function ExternalLink({ children, ...rest }: React.AnchorHTMLAttributes<HTMLAnchorElement>) {
    return (
        <a
            {...rest}
            target='_blank'
            rel='noopener noreferrer'
        >
            {children}
            <span className={styles.srOnly}>（在新标签页打开）</span>
        </a>
    );
}
