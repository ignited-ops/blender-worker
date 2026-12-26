import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import React from 'react';
import { Badge, StatusBadge } from '../../components/ui/Badge';
import { Button, LinkButton } from '../../components/ui/Button';
import { CopyField } from '../../components/ui/CopyField';
import { ExternalLink } from '../../components/ui/ExternalLink';
import { PageHeader, RefreshControl } from '../../components/ui/PageHeader';
import { Progress } from '../../components/ui/Progress';
import { RelativeTime } from '../../components/ui/RelativeTime';
import { EmptyState, ErrorState, Notice, SkeletonList, StaleNotice } from '../../components/ui/States';
import { ApiError } from '../../src/api/client';

describe('Button', () => {
    it('处理中时不能再点，并告诉读屏软件正在忙', async () => {
        const user = userEvent.setup();
        const onClick = jest.fn();
        render(
            <Button
                busy
                onClick={onClick}
            >
                刷新
            </Button>,
        );

        const button = screen.getByRole('button', { name: '刷新' });
        await user.click(button);

        expect(button).toBeDisabled();
        expect(button).toHaveAttribute('aria-busy', 'true');
        expect(onClick).not.toHaveBeenCalled();
    });

    it('平时可以点，也可以用键盘按', async () => {
        const user = userEvent.setup();
        const onClick = jest.fn();
        render(<Button onClick={onClick}>刷新</Button>);

        const button = screen.getByRole('button', { name: '刷新' });
        await user.click(button);
        await user.keyboard('{Enter}');

        expect(button).not.toHaveAttribute('aria-busy');
        expect(onClick).toHaveBeenCalledTimes(2);
    });

    it('默认不是提交按钮', () => {
        render(<Button>看看</Button>);

        expect(screen.getByRole('button', { name: '看看' })).toHaveAttribute('type', 'button');
    });

    it('类名里没有 undefined', () => {
        render(
            <>
                <Button variant='ghost'>复制</Button>
                <Button size='sm'>重试</Button>
                <LinkButton href='http://render.example.internal/'>渲染结果</LinkButton>
                <Badge tone='neutral'>离线</Badge>
                <Badge
                    tone='queue'
                    plain
                >
                    排队中
                </Badge>
                <Progress
                    value={0.2}
                    tone='queue'
                    label='进度'
                />
                <Notice tone='warn'>注意</Notice>
                <Notice tone='error'>出错了</Notice>
            </>,
        );

        const elements = document.querySelectorAll('[class]');
        expect(elements.length).toBeGreaterThan(8);
        elements.forEach((element) => {
            expect(element.getAttribute('class')).not.toContain('undefined');
        });
    });
});

describe('链接', () => {
    it('在新标签页打开，并告诉读屏软件', () => {
        render(<ExternalLink href='http://render.example.internal/w/render-a/app/jobs/1'>片头_v3</ExternalLink>);

        const link = screen.getByRole('link', { name: /^片头_v3\s*（在新标签页打开）$/ });
        expect(link).toHaveAttribute('href', 'http://render.example.internal/w/render-a/app/jobs/1');
        expect(link).toHaveAttribute('target', '_blank');
        expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    });

    it('长得像按钮的链接也一样', () => {
        render(
            <LinkButton
                href='http://render.example.internal/_native/render-a/'
                icon='external'
            >
                Flamenco 界面
            </LinkButton>,
        );

        const link = screen.getByRole('link', { name: /^Flamenco 界面\s*（在新标签页打开）$/ });
        expect(link).toHaveAttribute('target', '_blank');
        expect(link).toHaveAttribute('rel', 'noopener noreferrer');
        expect(link).toHaveClass('button');
    });
});

describe('状态标记', () => {
    it('任务的状态写成中文', () => {
        render(
            <StatusBadge
                status='pause-requested'
                group='running'
            />,
        );

        expect(screen.getByText('正在暂停')).toHaveClass('badge', 'badge_running');
    });

    it('不同的状态颜色不同，但总带着文字', () => {
        render(
            <>
                <Badge tone='failed'>异常</Badge>
                <Badge
                    tone='neutral'
                    plain
                >
                    离线
                </Badge>
            </>,
        );

        expect(screen.getByText('异常')).toHaveClass('badge_failed');
        expect(screen.getByText('异常')).not.toHaveClass('badge_plain');
        expect(screen.getByText('离线')).toHaveClass('badge_neutral', 'badge_plain');
    });
});

describe('Progress', () => {
    it('读屏软件能读到百分比和补充说明', () => {
        render(
            <Progress
                value={0.3}
                tone='running'
                label='片头_v3 的进度'
                detail='12 / 40 步'
            />,
        );

        const bar = screen.getByRole('progressbar', { name: '片头_v3 的进度' });
        expect(bar).toHaveAttribute('aria-valuenow', '30');
        expect(bar).toHaveAttribute('aria-valuemin', '0');
        expect(bar).toHaveAttribute('aria-valuemax', '100');
        expect(bar).toHaveAttribute('aria-valuetext', '30%，12 / 40 步');
    });

    it('旁边用文字写着百分比和补充说明，进度条的长度和百分比一致', () => {
        render(
            <Progress
                value={0.3}
                tone='running'
                label='片头_v3 的进度'
                detail='12 / 40 步'
            />,
        );

        expect(screen.getByText('30%')).toBeInTheDocument();
        expect(screen.getByText('12 / 40 步')).toBeInTheDocument();
        expect(screen.getByRole('progressbar').firstElementChild).toHaveStyle({ width: '30%' });
    });

    it('没有补充说明时只读百分比', () => {
        render(
            <Progress
                value={0}
                tone='queue'
                label='进度'
            />,
        );

        const bar = screen.getByRole('progressbar');
        expect(bar).toHaveAttribute('aria-valuenow', '0');
        expect(bar).toHaveAttribute('aria-valuetext', '0%');
    });

    it('差一点完成时不显示 100%', () => {
        render(
            <Progress
                value={0.999}
                tone='running'
                label='进度'
            />,
        );

        expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '99');
    });
});

describe('RelativeTime', () => {
    it('写成“多久以前”，完整的时间放在提示里', () => {
        const value = new Date(2026, 11, 26, 9, 5, 7).toISOString();
        render(
            <RelativeTime
                value={value}
                now={Date.parse(value) + 3 * 60 * 1000}
            />,
        );

        const time = screen.getByText('3 分钟前');
        expect(time.tagName).toBe('TIME');
        expect(time).toHaveAttribute('datetime', value);
        expect(time).toHaveAttribute('title', '2026-12-26 09:05:07');
    });
});

describe('CopyField', () => {
    const original = Object.getOwnPropertyDescriptor(window, 'isSecureContext');

    afterEach(() => {
        delete (navigator as unknown as { clipboard?: unknown }).clipboard;
        delete (document as unknown as { execCommand?: unknown }).execCommand;
        if (original) {
            Object.defineProperty(window, 'isSecureContext', original);
        } else {
            delete (window as unknown as { isSecureContext?: boolean }).isSecureContext;
        }
    });

    it('https 页面上用浏览器的剪贴板接口复制', async () => {
        const user = userEvent.setup();
        const writeText = jest.fn().mockResolvedValue(undefined);
        Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
        Object.defineProperty(window, 'isSecureContext', { configurable: true, value: true });
        render(
            <CopyField
                label='安装命令'
                value='bash bw-install.sh'
            />,
        );

        await user.click(screen.getByRole('button', { name: '复制安装命令' }));

        expect(writeText).toHaveBeenCalledWith('bash bw-install.sh');
        await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已复制'));
        expect(screen.getByRole('button', { name: '复制安装命令' })).toHaveTextContent('已复制');
    });

    it('http 页面上退回老办法复制', async () => {
        const user = userEvent.setup();
        const execCommand = jest.fn().mockReturnValue(true);
        Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand });
        Object.defineProperty(window, 'isSecureContext', { configurable: true, value: false });
        render(
            <CopyField
                label='提交地址'
                value='http://render.example.internal/w/render-a'
            />,
        );

        await user.click(screen.getByRole('button', { name: '复制提交地址' }));

        expect(execCommand).toHaveBeenCalledWith('copy');
        await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已复制'));
        expect(document.querySelector('textarea')).toBeNull();
    });

    it('“已复制”过一会儿变回“复制”', async () => {
        jest.useFakeTimers();
        try {
            const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
            Object.defineProperty(document, 'execCommand', { configurable: true, value: jest.fn().mockReturnValue(true) });
            render(
                <CopyField
                    label='提交地址'
                    value='http://render.example.internal/w/render-a'
                />,
            );

            await user.click(screen.getByRole('button', { name: '复制提交地址' }));
            await waitFor(() => expect(screen.getByRole('button', { name: '复制提交地址' })).toHaveTextContent('已复制'));

            act(() => {
                jest.advanceTimersByTime(2500);
            });

            expect(screen.getByRole('button', { name: '复制提交地址' })).toHaveTextContent(/^复制$/);
            expect(screen.getByRole('status')).toBeEmptyDOMElement();
        } finally {
            jest.useRealTimers();
        }
    });

    it('浏览器不让复制时请人手动复制，文字还在那里', async () => {
        const user = userEvent.setup();
        Object.defineProperty(document, 'execCommand', { configurable: true, value: jest.fn().mockReturnValue(false) });
        render(
            <CopyField
                label='提交地址'
                value='http://render.example.internal/w/render-a'
            />,
        );

        await user.click(screen.getByRole('button', { name: '复制提交地址' }));

        expect(await screen.findByText('浏览器不让自动复制，请手动选中上面的文字复制。')).toHaveAttribute('role', 'status');
        expect(screen.getByText('http://render.example.internal/w/render-a')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: '复制提交地址' })).toHaveTextContent(/^复制$/);
    });

    it('showLabel 为 false 时标签只给读屏软件', () => {
        render(
            <CopyField
                label='安装命令'
                value='x'
                showLabel={false}
            />,
        );

        expect(screen.getByText('安装命令')).toHaveClass('srOnly');
    });

    it('可以给“复制”按钮另起一个名字，用来区分页面上好几个同样的按钮', () => {
        render(
            <CopyField
                label='提交地址'
                copyLabel='复制 Render-A 的提交地址'
                value='http://render.example.internal/w/render-a'
            />,
        );

        expect(screen.getByRole('button', { name: '复制 Render-A 的提交地址' })).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: '复制提交地址' })).not.toBeInTheDocument();
    });

    it('多行的命令原样显示、原样复制', async () => {
        const user = userEvent.setup();
        const command = 'curl -fsSL http://render.example.internal/_dl/install.sh -o bw-install.sh\nbash bw-install.sh';
        let copied = '';
        const execCommand = jest.fn(() => {
            copied = (document.querySelector('textarea') as HTMLTextAreaElement).value;
            return true;
        });
        Object.defineProperty(document, 'execCommand', { configurable: true, value: execCommand });
        const { container } = render(
            <CopyField
                label='安装命令'
                value={command}
            />,
        );

        await user.click(screen.getByRole('button', { name: '复制安装命令' }));

        await waitFor(() => expect(copied).toBe(command));
        expect((container.querySelector('pre') as HTMLElement).textContent).toBe(command);
    });
});

describe('各种状态', () => {
    it('加载中的占位告诉读屏软件正在加载什么', () => {
        render(
            <SkeletonList
                rows={2}
                height={120}
                label='正在加载看板'
            />,
        );

        const status = screen.getByRole('status', { name: '正在加载看板' });
        expect(status).toHaveAttribute('aria-busy', 'true');
        expect(status.children).toHaveLength(2);
    });

    it('空状态有标题和说明', () => {
        render(
            <EmptyState title='还没有 blender worker 连上来'>
                <p>装好后它会自动出现在这里。</p>
            </EmptyState>,
        );

        expect(screen.getByRole('heading', { level: 2, name: '还没有 blender worker 连上来' })).toBeInTheDocument();
        expect(screen.getByRole('status')).toHaveTextContent('装好后它会自动出现在这里。');
    });

    it('加载失败时写出原因，可以重试', async () => {
        const user = userEvent.setup();
        const onRetry = jest.fn();
        render(
            <ErrorState
                error={new ApiError(0, 'network', '连不上 server')}
                onRetry={onRetry}
                retrying={false}
            >
                页面会自动再试。
            </ErrorState>,
        );

        const alert = screen.getByRole('alert');
        expect(alert).toHaveTextContent('加载失败');
        expect(alert).toHaveTextContent('连不上 server');
        expect(alert).toHaveTextContent('页面会自动再试。');

        await user.click(screen.getByRole('button', { name: '重试' }));

        expect(onRetry).toHaveBeenCalledTimes(1);
    });

    it('正在重试时按钮不能再点', () => {
        render(
            <ErrorState
                error={new ApiError(0, 'network', '连不上 server')}
                onRetry={() => undefined}
                retrying
            />,
        );

        expect(screen.getByRole('button', { name: '重试' })).toBeDisabled();
    });

    it('刷新失败的提示说明显示的是之前的数据，并带着原因和重试按钮', async () => {
        const user = userEvent.setup();
        const onRetry = jest.fn();
        render(
            <StaleNotice
                error={new ApiError(500, 'board_failed', '看板数据没有取到，请查看 server 的日志。')}
                onRetry={onRetry}
                retrying={false}
            />,
        );

        expect(screen.getByRole('alert')).toHaveTextContent(
            '刷新失败，下面显示的是之前的数据，可能已经过时；页面会自动重试。看板数据没有取到，请查看 server 的日志。',
        );

        await user.click(screen.getByRole('button', { name: '重试' }));

        expect(onRetry).toHaveBeenCalledTimes(1);
    });

    it('刷新失败的提示在没有错误时不显示', () => {
        const { container } = render(
            <StaleNotice
                error={null}
                onRetry={() => undefined}
                retrying={false}
            />,
        );

        expect(container).toBeEmptyDOMElement();
    });

    it('出错的提示会马上读给读屏软件，提醒的不会', () => {
        render(
            <>
                <Notice tone='error'>出错了</Notice>
                <Notice tone='warn'>留意一下</Notice>
            </>,
        );

        expect(screen.getByRole('alert')).toHaveTextContent('出错了');
        expect(screen.getByRole('note')).toHaveTextContent('留意一下');
    });
});

describe('页面的标题栏', () => {
    it('标题是一级标题，下面是一句说明，右边放操作', () => {
        render(
            <PageHeader
                title='Blender 渲染看板'
                sub='3 台 blender worker，2 台在线'
            >
                <button type='button'>刷新</button>
            </PageHeader>,
        );

        expect(screen.getByRole('heading', { level: 1, name: 'Blender 渲染看板' })).toBeInTheDocument();
        expect(screen.getByText('3 台 blender worker，2 台在线')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: '刷新' })).toBeInTheDocument();
    });

    it('没有说明时不留空的段落', () => {
        const { container } = render(<PageHeader title='Blender 渲染看板' />);

        expect(container.querySelector('p')).toBeNull();
    });
});

describe('刷新按钮', () => {
    it('写着数据是多久前更新的，并随时间更新', () => {
        jest.useFakeTimers();
        try {
            const now = Date.now();
            render(
                <RefreshControl
                    updatedAt={now}
                    refreshing={false}
                    onRefresh={() => undefined}
                />,
            );
            expect(screen.getByText('刚刚')).toBeInTheDocument();
            expect(screen.getByText('刚刚').parentElement).toHaveTextContent('刚刚更新');

            act(() => {
                jest.advanceTimersByTime(65000);
            });

            expect(screen.getByText('1 分钟前').parentElement).toHaveTextContent('1 分钟前更新');
        } finally {
            jest.useRealTimers();
        }
    });

    it('还没有数据时不写时间', () => {
        render(
            <RefreshControl
                updatedAt={null}
                refreshing
                onRefresh={() => undefined}
            />,
        );

        expect(screen.queryByText(/更新/)).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: '刷新' })).toBeDisabled();
    });

    it('点一下就刷新', async () => {
        const user = userEvent.setup();
        const onRefresh = jest.fn();
        render(
            <RefreshControl
                updatedAt={Date.now()}
                refreshing={false}
                onRefresh={onRefresh}
            />,
        );

        await user.click(screen.getByRole('button', { name: '刷新' }));

        expect(onRefresh).toHaveBeenCalledTimes(1);
    });
});
