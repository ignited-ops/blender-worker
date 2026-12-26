import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, toApiError } from '../api/client';

export interface PollingState<T> {
    data: T | null;
    /** 最近一次加载失败的原因。之前加载到的 data 会保留着，页面可以继续显示旧数据。 */
    error: ApiError | null;
    /** 第一次加载还没有结果 */
    loading: boolean;
    /** 第一次加载，或者用户主动点了刷新，还没回来 */
    refreshing: boolean;
    /** 最近一次加载成功的时刻（毫秒时间戳）；还没成功过时为 null */
    updatedAt: number | null;
    refresh: () => Promise<void>;
}

interface Internal<T> {
    data: T | null;
    error: ApiError | null;
    loading: boolean;
    refreshing: boolean;
    updatedAt: number | null;
}

/**
 * 加载数据，并每隔 intervalMs 毫秒刷新一次。
 * - 页面切到后台时停止刷新，切回来立刻刷新一次；
 * - 上一次请求还没回来时不发起新的定时刷新；
 * - 加载失败不会停下来：到了下一次还是照常去取，相当于自动重试。
 */
export function usePolling<T>(load: (signal: AbortSignal) => Promise<T>, intervalMs: number): PollingState<T> {
    // 一挂载就开始第一次加载，所以一开始就是“正在刷新”
    const [state, setState] = useState<Internal<T>>({
        data: null,
        error: null,
        loading: true,
        refreshing: true,
        updatedAt: null,
    });
    const loadRef = useRef(load);
    useEffect(() => {
        loadRef.current = load;
    }, [load]);
    const sequence = useRef(0);
    const inFlight = useRef<AbortController | null>(null);

    /** 加载一次。上一次还没回来时：replace 为 true 就取消它重新加载，否则这一次不发 */
    const run = useCallback(async (replace: boolean): Promise<void> => {
        if (inFlight.current) {
            if (!replace) {
                return;
            }
            inFlight.current.abort();
        }
        const id = ++sequence.current;
        const controller = new AbortController();
        inFlight.current = controller;
        try {
            const data = await loadRef.current(controller.signal);
            if (id === sequence.current) {
                setState({ data, error: null, loading: false, refreshing: false, updatedAt: Date.now() });
            }
        } catch (error) {
            const apiError = toApiError(error);
            if (id === sequence.current && apiError.code !== 'aborted') {
                setState((prev) => ({ ...prev, error: apiError, loading: false, refreshing: false }));
            }
        } finally {
            if (inFlight.current === controller) {
                inFlight.current = null;
            }
        }
    }, []);

    useEffect(() => {
        run(true);
        const timer = window.setInterval(() => !document.hidden && run(false), intervalMs);
        const onVisible = () => !document.hidden && run(false);
        document.addEventListener('visibilitychange', onVisible);
        return () => {
            sequence.current += 1; // 作废还在路上的请求
            if (inFlight.current) {
                inFlight.current.abort();
                inFlight.current = null;
            }
            window.clearInterval(timer);
            document.removeEventListener('visibilitychange', onVisible);
        };
    }, [intervalMs, run]);

    const refresh = useCallback(() => {
        setState((prev) => ({ ...prev, refreshing: true }));
        return run(true);
    }, [run]);

    return { ...state, refresh };
}
