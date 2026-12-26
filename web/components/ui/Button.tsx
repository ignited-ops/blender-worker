import React from 'react';
import { ExternalLink } from './ExternalLink';
import { Icon, IconName } from './Icon';
import styles from './ui.module.css';

export type ButtonVariant = 'secondary' | 'ghost';

interface CommonProps {
    variant?: ButtonVariant;
    size?: 'md' | 'sm';
    icon?: IconName;
}

function classNames(variant: ButtonVariant, size: 'md' | 'sm', extra?: string): string {
    return [styles.button, styles[`button_${variant}`], size === 'sm' ? styles.button_sm : '', extra || ''].filter(Boolean).join(' ');
}

export type ButtonProps = CommonProps &
    React.ButtonHTMLAttributes<HTMLButtonElement> & {
        /** 正在处理：显示转圈并禁止再点 */
        busy?: boolean;
    };

export function Button({ variant = 'secondary', size = 'md', icon, busy, className, children, disabled, ...rest }: ButtonProps) {
    return (
        <button
            type='button'
            {...rest}
            className={classNames(variant, size, className)}
            disabled={disabled || busy}
            aria-busy={busy || undefined}
        >
            {busy ? (
                <Icon
                    name='refresh'
                    spin
                />
            ) : (
                icon && <Icon name={icon} />
            )}
            {children}
        </button>
    );
}

export type LinkButtonProps = CommonProps & React.AnchorHTMLAttributes<HTMLAnchorElement>;

/** 长得像按钮的链接。和 ExternalLink 一样，在新标签页打开。 */
export function LinkButton({ variant = 'secondary', size = 'md', icon, className, children, ...rest }: LinkButtonProps) {
    return (
        <ExternalLink
            {...rest}
            className={classNames(variant, size, className)}
        >
            {icon && <Icon name={icon} />}
            {children}
        </ExternalLink>
    );
}
