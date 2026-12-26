import { act, renderHook } from '@testing-library/react';
import { ApiError } from '../../src/api/client';
import { usePolling } from '../../src/hooks/usePolling';

/** 让已经 resolve 的 Promise 跑完后面的 then */
async function flush(): Promise<void> {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
    });
}

async function advance(ms: number): Promise<void> {
    await act(async () => {
        jest.advanceTimersByTime(ms);
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
    });
}

/** 一个永远不返回的请求 */
function never(): Promise<never> {
    return new Promise<never>(() => {
        // 故意不 resolve
    });
}

function setHidden(hidden: boolean): void {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event('visibilitychange'));
}

beforeEach(() => {
    jest.useFakeTimers();
});

afterEach(() => {
    setHidden(false);
    jest.useRealTimers();
});

describe('usePolling', () => {
    it('一开始就加载一次', async () => {
        const load = jest.fn().mockResolvedValue({ n: 1 });
        const { result } = renderHook(() => usePolling(load, 5000));

        expect(result.current.loading).toBe(true);
        expect(result.current.data).toBeNull();
        expect(result.current.updatedAt).toBeNull();

        await flush();

        expect(load).toHaveBeenCalledTimes(1);
        expect(result.current.loading).toBe(false);
        expect(result.current.refreshing).toBe(false);
        expect(result.current.data).toEqual({ n: 1 });
        expect(result.current.error).toBeNull();
    });

    it('记下数据是什么时候取到的', async () => {
        jest.setSystemTime(new Date('2026-12-26T02:30:00Z'));
        const load = jest.fn().mockResolvedValue('ok');
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        expect(result.current.updatedAt).toBe(Date.parse('2026-12-26T02:30:00Z'));

        await advance(5000);

        expect(result.current.updatedAt).toBe(Date.parse('2026-12-26T02:30:05Z'));
    });

    it('按指定的间隔定时刷新', async () => {
        const load = jest.fn().mockResolvedValue('ok');
        renderHook(() => usePolling(load, 5000));
        await flush();

        await advance(4999);
        expect(load).toHaveBeenCalledTimes(1);

        await advance(1);
        expect(load).toHaveBeenCalledTimes(2);

        await advance(5000);
        await advance(5000);
        expect(load).toHaveBeenCalledTimes(4);
    });

    it('页面在后台时不刷新，切回来立刻刷新一次', async () => {
        const load = jest.fn().mockResolvedValue('ok');
        renderHook(() => usePolling(load, 5000));
        await flush();

        setHidden(true);
        await advance(60000);
        expect(load).toHaveBeenCalledTimes(1);

        setHidden(false);
        await flush();
        expect(load).toHaveBeenCalledTimes(2);

        await advance(5000);
        expect(load).toHaveBeenCalledTimes(3);
    });

    it('上一次还没回来时，定时刷新不重复发请求', async () => {
        const load = jest.fn(() => never());
        renderHook(() => usePolling(load, 1000));
        await flush();

        await advance(5000);

        expect(load).toHaveBeenCalledTimes(1);
    });

    it('第一次加载失败时给出原因，没有数据', async () => {
        const load = jest.fn().mockRejectedValue(new ApiError(0, 'network', '连不上 server'));
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        expect(result.current.loading).toBe(false);
        expect(result.current.refreshing).toBe(false);
        expect(result.current.data).toBeNull();
        expect(result.current.updatedAt).toBeNull();
        expect(result.current.error).toMatchObject({ code: 'network', message: '连不上 server' });
    });

    it('刷新失败时留着之前的数据和它的时间，同时给出原因', async () => {
        jest.setSystemTime(new Date('2026-12-26T02:30:00Z'));
        const load = jest
            .fn()
            .mockResolvedValueOnce({ n: 1 })
            .mockRejectedValueOnce(new ApiError(0, 'network', '连不上 server'));
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        await advance(5000);

        expect(result.current.data).toEqual({ n: 1 });
        expect(result.current.updatedAt).toBe(Date.parse('2026-12-26T02:30:00Z'));
        expect(result.current.error).toMatchObject({ code: 'network', message: '连不上 server' });
        expect(result.current.loading).toBe(false);
    });

    it('失败之后照常定时再取，成功了错误就消失', async () => {
        const load = jest
            .fn()
            .mockRejectedValueOnce(new ApiError(500, 'board_failed', '看板数据没有取到'))
            .mockRejectedValueOnce(new ApiError(500, 'board_failed', '看板数据没有取到'))
            .mockResolvedValueOnce({ n: 2 });
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();
        expect(result.current.error).not.toBeNull();

        await advance(5000);
        expect(load).toHaveBeenCalledTimes(2);
        expect(result.current.error).not.toBeNull();
        expect(result.current.data).toBeNull();

        await advance(5000);

        expect(load).toHaveBeenCalledTimes(3);
        expect(result.current.error).toBeNull();
        expect(result.current.data).toEqual({ n: 2 });
    });

    it('不是 ApiError 的失败也整理成带说明的错误', async () => {
        const load = jest.fn().mockRejectedValue(new Error('boom'));
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        expect(result.current.error).toBeInstanceOf(ApiError);
        expect(result.current.error).toMatchObject({ code: 'unknown', message: 'boom' });
    });

    it('手动刷新会立刻重新加载，哪怕上一次还没回来', async () => {
        const signals: AbortSignal[] = [];
        let resolveFirst: (value: string) => void = () => undefined;
        const load = jest
            .fn()
            .mockImplementationOnce((signal: AbortSignal) => {
                signals.push(signal);
                return new Promise<string>((resolve) => {
                    resolveFirst = resolve;
                });
            })
            .mockImplementationOnce((signal: AbortSignal) => {
                signals.push(signal);
                return Promise.resolve('second');
            });
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        await act(async () => {
            await result.current.refresh();
        });

        expect(load).toHaveBeenCalledTimes(2);
        expect(signals[0].aborted).toBe(true);
        expect(signals[1].aborted).toBe(false);
        expect(result.current.data).toBe('second');

        // 第一次请求晚到的结果不能盖掉新的
        await act(async () => {
            resolveFirst('first');
            await Promise.resolve();
        });
        expect(result.current.data).toBe('second');
    });

    it('手动刷新期间 refreshing 为 true', async () => {
        let resolveSecond: (value: string) => void = () => undefined;
        const load = jest
            .fn()
            .mockResolvedValueOnce('first')
            .mockImplementationOnce(
                () =>
                    new Promise<string>((resolve) => {
                        resolveSecond = resolve;
                    }),
            );
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        act(() => {
            result.current.refresh();
        });
        expect(result.current.refreshing).toBe(true);
        expect(result.current.data).toBe('first');

        await act(async () => {
            resolveSecond('second');
            await Promise.resolve();
        });
        expect(result.current.refreshing).toBe(false);
        expect(result.current.data).toBe('second');
    });

    it('定时刷新期间 refreshing 不变，页面上的按钮不会跟着闪', async () => {
        let resolveSecond: (value: string) => void = () => undefined;
        const load = jest
            .fn()
            .mockResolvedValueOnce('first')
            .mockImplementationOnce(
                () =>
                    new Promise<string>((resolve) => {
                        resolveSecond = resolve;
                    }),
            );
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        await advance(5000);
        expect(load).toHaveBeenCalledTimes(2);
        expect(result.current.refreshing).toBe(false);

        await act(async () => {
            resolveSecond('second');
            await Promise.resolve();
        });
        expect(result.current.data).toBe('second');
    });

    it('组件卸载时取消还在路上的请求，并停止定时刷新', async () => {
        let signal: AbortSignal | null = null;
        const load = jest.fn((received: AbortSignal) => {
            signal = received;
            return never();
        });
        const { unmount } = renderHook(() => usePolling(load, 1000));
        await flush();

        unmount();
        await advance(10000);
        setHidden(false);

        expect((signal as unknown as AbortSignal).aborted).toBe(true);
        expect(load).toHaveBeenCalledTimes(1);
    });

    it('被取消的请求不算出错', async () => {
        const load = jest.fn().mockRejectedValue(new ApiError(0, 'aborted', '请求已取消'));
        const { result } = renderHook(() => usePolling(load, 5000));
        await flush();

        expect(result.current.error).toBeNull();
    });

    it('总是调用最新的加载函数', async () => {
        const first = jest.fn().mockResolvedValue('first');
        const second = jest.fn().mockResolvedValue('second');
        const { result, rerender } = renderHook(({ load }) => usePolling(load, 5000), { initialProps: { load: first } });
        await flush();

        rerender({ load: second });
        await advance(5000);

        expect(first).toHaveBeenCalledTimes(1);
        expect(second).toHaveBeenCalledTimes(1);
        expect(result.current.data).toBe('second');
    });
});
