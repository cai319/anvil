/**
 * Synchronous in-flight mutation guard.
 *
 * Two clicks in the same frame both run before React can render a disabled
 * button, so "busy" state alone cannot prevent duplicate mutations. Callers
 * claim a stable key synchronously before awaiting the request; a duplicate
 * key is rejected immediately and released only when the request settles.
 */
export interface MutationGate {
  /** Claim `key`; false when a mutation with the same key is still running. */
  begin(key: string): boolean;
  /** Release `key` after the mutation settles (idempotent). */
  end(key: string): void;
  isBusy(key: string): boolean;
  anyBusy(): boolean;
  activeKeys(): string[];
}

export function createMutationGate(): MutationGate {
  const active = new Set<string>();
  return {
    begin(key) {
      if (active.has(key)) return false;
      active.add(key);
      return true;
    },
    end(key) {
      active.delete(key);
    },
    isBusy(key) {
      return active.has(key);
    },
    anyBusy() {
      return active.size > 0;
    },
    activeKeys() {
      return [...active];
    },
  };
}
