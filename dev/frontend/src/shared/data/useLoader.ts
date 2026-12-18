import { useCallback, useEffect, useRef, useState } from "react";
import { isAbortError } from "../api/requestControl";
import { createLatestRequestGate } from "./requestSequence";

/**
 * Explicit resource state for one loader. Failures never collapse to an empty
 * value: `error` is set and the last successful `data` is retained.
 */
export interface LoaderState<T> {
  data: T;
  loading: boolean;
  /** True only after at least one successful load for the current resource. */
  loaded: boolean;
  error: string | null;
}

export interface LoaderRunOptions {
  /** Caller cancellation (e.g. component unmount or parent coordinator). */
  signal?: AbortSignal;
  /** Background refresh: keep loading false so the UI does not flash. */
  silent?: boolean;
}

export interface LoaderController<T> {
  state: LoaderState<T>;
  /**
   * Start a load. Any previous in-flight load is aborted and its response is
   * discarded. Resolves with the value when current, or undefined when the
   * request was superseded, cancelled, failed or aborted.
   */
  run: (options?: LoaderRunOptions) => Promise<T | undefined>;
  cancel: () => void;
  /** Drop current data/error and abort pending work (e.g. switching task id). */
  reset: (data?: T) => void;
  /** Apply server-authoritative data outside a load (e.g. command response). */
  setData: (next: T | ((prev: T) => T)) => void;
}

export function useLoader<T>(
  load: (signal: AbortSignal) => Promise<T>,
  initialData: T,
): LoaderController<T> {
  const loadRef = useRef(load);
  loadRef.current = load;
  const initialRef = useRef(initialData);
  initialRef.current = initialData;
  const gateRef = useRef(createLatestRequestGate());
  const controllerRef = useRef<AbortController | null>(null);
  const mountedRef = useRef(true);
  const [state, setState] = useState<LoaderState<T>>({
    data: initialData,
    loading: false,
    loaded: false,
    error: null,
  });

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      gateRef.current.invalidate();
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, []);

  const run = useCallback(async (options: LoaderRunOptions = {}) => {
    if (!mountedRef.current) return undefined;
    const token = gateRef.current.begin();
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;

    let removeExternal: (() => void) | undefined;
    if (options.signal) {
      if (options.signal.aborted) controller.abort(options.signal.reason);
      else {
        const onAbort = () => controller.abort(options.signal?.reason);
        options.signal.addEventListener("abort", onAbort, { once: true });
        removeExternal = () => options.signal?.removeEventListener("abort", onAbort);
      }
    }

    setState((prev) => ({
      ...prev,
      loading: options.silent ? prev.loading : true,
      error: null,
    }));

    try {
      const data = await loadRef.current(controller.signal);
      if (!gateRef.current.isCurrent(token) || controller.signal.aborted) {
        return undefined;
      }
      if (mountedRef.current) {
        setState({ data, loading: false, loaded: true, error: null });
      }
      return data;
    } catch (error) {
      const current = gateRef.current.isCurrent(token);
      if (!current || controller.signal.aborted || isAbortError(error)) {
        if (current && mountedRef.current && !controller.signal.aborted) {
          setState((prev) => ({ ...prev, loading: false }));
        } else if (current && mountedRef.current) {
          setState((prev) => ({ ...prev, loading: false }));
        }
        return undefined;
      }
      if (mountedRef.current) {
        setState((prev) => ({
          ...prev,
          loading: false,
          error: String(error),
        }));
      }
      return undefined;
    } finally {
      removeExternal?.();
      if (controllerRef.current === controller) controllerRef.current = null;
    }
  }, []);

  const cancel = useCallback(() => {
    gateRef.current.invalidate();
    controllerRef.current?.abort();
    controllerRef.current = null;
    if (mountedRef.current) {
      setState((prev) => ({ ...prev, loading: false }));
    }
  }, []);

  const reset = useCallback((data?: T) => {
    gateRef.current.invalidate();
    controllerRef.current?.abort();
    controllerRef.current = null;
    if (mountedRef.current) {
      setState({
        data: data === undefined ? initialRef.current : data,
        loading: false,
        loaded: false,
        error: null,
      });
    }
  }, []);

  const setData = useCallback((next: T | ((prev: T) => T)) => {
    gateRef.current.invalidate();
    controllerRef.current?.abort();
    controllerRef.current = null;
    if (mountedRef.current) {
      setState((prev) => ({
        data: typeof next === "function"
          ? (next as (value: T) => T)(prev.data)
          : next,
        loading: false,
        loaded: true,
        error: null,
      }));
    }
  }, []);

  return { state, run, cancel, reset, setData };
}
