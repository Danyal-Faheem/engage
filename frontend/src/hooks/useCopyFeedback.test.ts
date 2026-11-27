import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

interface HookSlot<T> {
  value: T;
}

interface CallbackSlot<T> {
  fn: T;
  deps: readonly unknown[] | undefined;
}

interface EffectRecord {
  deps: readonly unknown[] | undefined;
  cleanup: (() => void) | undefined;
}

const hookState = {
  cursor: 0,
  effectCursor: 0,
  slots: [] as Array<HookSlot<unknown> | CallbackSlot<unknown>>,
  effects: [] as Array<EffectRecord | undefined>,
  pendingEffects: [] as Array<() => void>,
};

function depsChanged(
  prev: readonly unknown[] | undefined,
  next: readonly unknown[] | undefined,
): boolean {
  if (!prev || !next || prev.length !== next.length) return true;
  return next.some((dep, i) => !Object.is(dep, prev[i]));
}

vi.mock("react", () => ({
  useState: <T>(initial: T | (() => T)) => {
    const idx = hookState.cursor++;
    if (!hookState.slots[idx]) {
      const value = typeof initial === "function" ? (initial as () => T)() : initial;
      hookState.slots[idx] = { value };
    }
    const slot = hookState.slots[idx] as HookSlot<T>;
    const setter = (next: T | ((prev: T) => T)) => {
      slot.value = typeof next === "function" ? (next as (prev: T) => T)(slot.value) : next;
    };
    return [slot.value, setter] as const;
  },
  useRef: <T>(initial: T) => {
    const idx = hookState.cursor++;
    if (!hookState.slots[idx]) {
      hookState.slots[idx] = { value: { current: initial } };
    }
    return (hookState.slots[idx] as HookSlot<{ current: T }>).value;
  },
  useCallback: <T extends (...args: never[]) => unknown>(fn: T, deps?: readonly unknown[]) => {
    const idx = hookState.cursor++;
    const prev = hookState.slots[idx] as CallbackSlot<T> | undefined;
    if (!prev || depsChanged(prev.deps, deps)) {
      hookState.slots[idx] = { fn, deps };
      return fn;
    }
    return prev.fn;
  },
  useEffect: (effect: () => (() => void) | undefined, deps?: readonly unknown[]) => {
    const idx = hookState.effectCursor++;
    const prev = hookState.effects[idx];
    if (!prev || depsChanged(prev.deps, deps)) {
      hookState.pendingEffects.push(() => {
        prev?.cleanup?.();
        const cleanup = effect();
        hookState.effects[idx] = { deps, cleanup };
      });
    }
  },
}));

import { useCopyFeedback } from "./useCopyFeedback";

function mountCopyHook(resetMs?: number) {
  hookState.cursor = 0;
  hookState.effectCursor = 0;
  hookState.slots = [];
  hookState.effects = [];
  hookState.pendingEffects = [];

  const render = () => {
    hookState.cursor = 0;
    hookState.effectCursor = 0;
    const result = useCopyFeedback(resetMs);
    for (const run of hookState.pendingEffects.splice(0)) {
      run();
    }
    return result;
  };

  let latest = render();
  return {
    current: () => {
      latest = render();
      return latest;
    },
    unmount: () => {
      for (const record of hookState.effects) {
        record?.cleanup?.();
      }
    },
  };
}

describe("useCopyFeedback", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal("window", {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("sets copied=true on success and resets after resetMs", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    const hook = mountCopyHook(1500);
    expect(hook.current().copied).toBe(false);
    expect(hook.current().copyFailed).toBe(false);

    await expect(hook.current().copy("482913")).resolves.toBe(true);
    expect(writeText).toHaveBeenCalledWith("482913");
    expect(hook.current().copied).toBe(true);
    expect(hook.current().copyFailed).toBe(false);

    vi.advanceTimersByTime(1499);
    expect(hook.current().copied).toBe(true);

    vi.advanceTimersByTime(1);
    expect(hook.current().copied).toBe(false);
    hook.unmount();
  });

  it("sets copyFailed=true when clipboard fails and clears after timeout", async () => {
    vi.stubGlobal("navigator", {});

    const hook = mountCopyHook();
    await expect(hook.current().copy("482913")).resolves.toBe(false);
    expect(hook.current().copied).toBe(false);
    expect(hook.current().copyFailed).toBe(true);

    vi.advanceTimersByTime(4000);
    expect(hook.current().copyFailed).toBe(false);
    hook.unmount();
  });

  it("clears active timers on unmount and ignores late clipboard resolution", async () => {
    let resolveWrite!: () => void;
    const writeText = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveWrite = resolve;
        }),
    );
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    const hook = mountCopyHook();
    const pending = hook.current().copy("secret-pin");
    hook.unmount();
    resolveWrite();

    await expect(pending).resolves.toBe(false);
    expect(hook.current().copied).toBe(false);
    expect(hook.current().copyFailed).toBe(false);
  });

  it("resets feedback state immediately when reset() is called", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });

    const hook = mountCopyHook();
    await hook.current().copy("123456");
    expect(hook.current().copied).toBe(true);

    hook.current().reset();
    expect(hook.current().copied).toBe(false);
    expect(hook.current().copyFailed).toBe(false);
    hook.unmount();
  });
});
