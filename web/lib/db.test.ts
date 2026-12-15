import { afterEach, describe, expect, it, vi } from "vitest";
import { cancellableQuery, QUERY_TIMEOUT_MS } from "./db";

afterEach(() => vi.useRealTimers());

function pendingQuery() {
  let reject!: (error: Error) => void;
  const promise = new Promise<never>((_, rejectPromise) => { reject = rejectPromise; });
  const cancel = vi.fn(() => reject(new Error("query cancelled")));
  return Object.assign(promise, { cancel });
}

describe("database cancellation", () => {
  it("cancels on abort and clears the deadline", async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const query = pendingQuery();
    const result = cancellableQuery(query, controller.signal);
    const rejected = expect(result).rejects.toThrow("query cancelled");
    controller.abort();
    await rejected;
    expect(query.cancel).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("enforces a client deadline even without a request signal", async () => {
    vi.useFakeTimers();
    const query = pendingQuery();
    const rejected = expect(cancellableQuery(query)).rejects.toThrow("query cancelled");
    await vi.advanceTimersByTimeAsync(QUERY_TIMEOUT_MS);
    await rejected;
    expect(query.cancel).toHaveBeenCalledOnce();
  });

  it("does not start an already-aborted query", async () => {
    const query = { then: vi.fn(), cancel: vi.fn() };
    await expect(cancellableQuery(query, AbortSignal.abort())).rejects.toThrow();
    expect(query.then).not.toHaveBeenCalled();
  });

  it("removes the abort listener after a successful query", async () => {
    const controller = new AbortController();
    const query = Object.assign(Promise.resolve(42), { cancel: vi.fn() });
    expect(await cancellableQuery(query, controller.signal)).toBe(42);
    controller.abort();
    expect(query.cancel).not.toHaveBeenCalled();
  });
});
