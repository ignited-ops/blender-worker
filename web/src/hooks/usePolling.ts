import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, toApiError } from '../api/client';

export interface PollingState<T> {
    data: T | null;
    /** 最近一次加载失败的原因。之前加载到的 data 会保留着，页面可以继续显示旧数据。 */
    error: ApiError | null;
    /** 第一次加载还没有结果 */
    loading: boolean;
    /** 用户主动点了刷新，还没回来 */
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
    const [state, setState] = useState<Internal<T>>({
        data: null,
        error: null,
        loading: true,
        refreshing: false,
        updatedAt: null,
    });
    const loadRef = useRef(load);
    loadRef.current = load;
    const sequence = useRef(0);
    const inFlight = useRef<AbortController | null>(null);

    const run = useCallback(async (manual: boolean): Promise<void> => {
        if (inFlight.current) {
            if (!manual) {
                return;
            }
            inFlight.current.abort();
        }
        const id = ++sequence.current;
        const controller = new AbortController();
        inFlight.current = controller;
        if (manual) {
            setState((prev) => ({ ...prev, refreshing: true }));
        }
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

    const refresh = useCallback(() => run(true), [run]);

    return { ...state, refresh };
}
