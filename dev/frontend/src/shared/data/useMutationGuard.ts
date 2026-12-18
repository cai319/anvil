import { useCallback, useEffect, useRef, useState } from "react";
import { createMutationGate } from "./mutationGuard";

export type MutationRunResult<T> =
  | { status: "ran"; key: string; value: T }
  | { status: "failed"; key: string; error: unknown }
  | { status: "skipped"; key: string };

export interface MutationGuard {
  /** True while any keyed mutation is in flight (for disabling controls). */
  busy: boolean;
  /** Keys claimed and still in flight. */
  activeKeys: string[];
  isBusy: (key: string) => boolean;
  /**
   * Run `fn` once per `key`. A duplicate invocation while the first is still
   * pending resolves with `{status: "skipped"}` without calling `fn` again.
   * Errors are returned as an explicit failed outcome and always release the
   * key, so a failed action can be retried.
   */
  run: <T>(key: string, fn: () => Promise<T>) => Promise<MutationRunResult<T>>;
}

export function useMutationGuard(): MutationGuard {
  const gateRef = useRef(createMutationGate());
  const mountedRef = useRef(true);
  const [activeKeys, setActiveKeys] = useState<string[]>([]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const sync = useCallback(() => {
    if (mountedRef.current) setActiveKeys(gateRef.current.activeKeys());
  }, []);

  const run = useCallback(async <T,>(
    key: string,
    fn: () => Promise<T>,
  ): Promise<MutationRunResult<T>> => {
    if (!gateRef.current.begin(key)) return { status: "skipped", key };
    sync();
    try {
      const value = await fn();
      return { status: "ran", key, value };
    } catch (error) {
      return { status: "failed", key, error };
    } finally {
      gateRef.current.end(key);
      sync();
    }
  }, [sync]);

  const isBusy = useCallback((key: string) => gateRef.current.isBusy(key), []);

  return {
    busy: activeKeys.length > 0,
    activeKeys,
    isBusy,
    run,
  };
}
