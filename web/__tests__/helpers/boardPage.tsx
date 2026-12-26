/**
 * 测试看板页面用的工具。页面是真的 pages/index.tsx，数据来自假的 server，时间停在 fixtures 里的 NOW。
 *
 * 测试里要打开页面，请用这里的 show / open / openWith / serverHtml / hydrate，不要自己 import 页面：
 * 下面那两个替身要在页面加载之前登记好，由这个文件来 import 页面才能保证先后。
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';
import { renderToString } from 'react-dom/server';
import BoardRoute from '../../pages/index';
import type { Board } from '../../src/api/types';
import { FakeServer, installFakeServer } from './fakeServer';
import { NOW, SERVER_URL } from './fixtures';

// NFES 的页面基类和 <Head> 离开 NFES 的运行环境用不了，测试里换成最简单的替身：
// 页面基类就是普通的 React 组件，<Head> 把里面的内容原样渲染出来
jest.mock('@ctrip/nfes', () => {
    const { Component } = jest.requireActual('react');
    return { __esModule: true, BasePage: Component };
});
jest.mock('@ctrip/nfes-next/head', () => ({
    __esModule: true,
    default: (props: { children: unknown }) => props.children,
}));

/** server 没取到看板数据时的回应 */
export const BOARD_FAILED = { status: 500, body: { error: 'board_failed', message: '看板数据没有取到，请查看 server 的日志。提交和渲染不受影响。' } };

/** 页面上应该给出的两条接入命令 */
export const WORKER_COMMAND = `curl -fsSL ${SERVER_URL}/_dl/install.sh -o bw-install.sh\nBW_SERVER_URL=${SERVER_URL} BW_TOKEN=<加入口令> BW_WORKER_NAME=<这台的名字> bash bw-install.sh`;
export const SKILL_COMMAND = `curl -fsSL ${SERVER_URL}/_dl/install-skill.sh | bash`;

/** 每个测试开始前调用：时间换成假的并停在 NOW，装上假的 server */
export function startBoardTest(): FakeServer {
    jest.useFakeTimers();
    jest.setSystemTime(new Date(NOW));
    return installFakeServer();
}

/** 每个测试结束后调用：把测试里动过的东西还原 */
export function endBoardTest(): void {
    setHidden(false);
    delete (document as unknown as { execCommand?: unknown }).execCommand;
    jest.useRealTimers();
}

/** 过去 ms 毫秒，期间发出的请求都走完 */
export async function advance(ms: number): Promise<void> {
    await act(async () => {
        await jest.advanceTimersByTimeAsync(ms);
    });
}

/** 打开页面，不等第一次加载的结果 */
export function show(): void {
    render(<BoardRoute />);
}

/** 打开页面，等第一次加载有了结果 */
export async function open(): Promise<void> {
    show();
    await advance(0);
}

/** 服务端渲染出来的 HTML。NFES 先在服务端把页面渲染一遍，浏览器再接手。 */
export function serverHtml(): string {
    return renderToString(<BoardRoute />);
}

/** 浏览器接手服务端渲染出来的 HTML */
export function hydrate(html: string): void {
    const container = document.createElement('div');
    container.innerHTML = html;
    document.body.appendChild(container);
    render(<BoardRoute />, { container, hydrate: true });
}

/** 让 server 返回这份看板，然后打开页面 */
export async function openWith(server: FakeServer, board: Board): Promise<void> {
    server.on('/board', board);
    await open();
}

/** 模拟用户的鼠标和键盘。时间是假的，所以要告诉它怎么让时间往前走。 */
export function setupUser() {
    return userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
}

/** 把页面切到后台（true）或切回来（false） */
export function setHidden(hidden: boolean): void {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event('visibilitychange'));
}

/** 测试环境里没有剪贴板：装一个假的“复制”，记下复制了什么 */
export function installClipboard(): { text: string } {
    const copied = { text: '' };
    Object.defineProperty(document, 'execCommand', {
        configurable: true,
        value: jest.fn(() => {
            copied.text = (document.querySelector('textarea') as HTMLTextAreaElement).value;
            return true;
        }),
    });
    return copied;
}

/** 一台 blender worker 的那一块 */
export function card(name: string): HTMLElement {
    return screen.getByRole('article', { name });
}

/** 卡片顶上的那一行：名字、状态、链接 */
export function header(name: string): HTMLElement {
    return card(name).querySelector('header') as HTMLElement;
}

/** 卡片里列出的机器情况：{ 名称: 内容 } */
export function facts(name: string): { [label: string]: string } {
    const result: { [label: string]: string } = {};
    card(name)
        .querySelectorAll('dt')
        .forEach((dt) => {
            result[dt.textContent || ''] = (dt.nextElementSibling as HTMLElement).textContent || '';
        });
    return result;
}

/** 页面上所有可以复制的文字 */
export function copyable(): string[] {
    return Array.from(document.querySelectorAll('pre')).map((pre) => pre.textContent || '');
}

/** 链接读给读屏软件的名字：前面可以带一段说明，后面总带着“在新标签页打开” */
export function linkName(...parts: string[]): RegExp {
    return new RegExp(`^${[...parts, '（在新标签页打开）'].join('\\s*')}$`);
}
