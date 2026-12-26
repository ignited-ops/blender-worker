import React from 'react';
import styles from './ui.module.css';

export type IconName = 'refresh' | 'copy' | 'check' | 'external';

const PATHS: { [name in IconName]: string } = {
    refresh: 'M8 2.5a5.5 5.5 0 1 0 5.3 7h-1.6A4 4 0 1 1 8 4c1 0 2 .4 2.7 1.1L8.5 7.3H14V1.8l-2.2 2.2A5.5 5.5 0 0 0 8 2.5z',
    copy: 'M5.5 1.5h8v10h-2V4h-6zM2.5 4.5h7v10h-7zM4 6v7h4V6z',
    check: 'M6.2 11.6 2.8 8.2l1.1-1.1 2.3 2.3 5.9-5.9 1.1 1.1z',
    external: 'M9 2h5v5h-1.5V4.6L7.6 9.5 6.5 8.4l4.9-4.9H9zM3 4h4v1.5H4.5v6h6V9H12v4H3z',
};

/** 装饰性的小图标。旁边总有文字，或者所在的按钮有 aria-label。 */
export function Icon({ name, spin }: { name: IconName; spin?: boolean }) {
    return (
        <svg
            className={`${styles.icon}${spin ? ` ${styles.spin}` : ''}`}
            viewBox='0 0 16 16'
            fill='currentColor'
            aria-hidden='true'
            focusable='false'
        >
            <path d={PATHS[name]} />
        </svg>
    );
}
