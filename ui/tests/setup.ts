import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// jsdom has no IntersectionObserver; report every observed node as visible so lazy players mount.
globalThis.IntersectionObserver ??= class {
  callback: IntersectionObserverCallback;
  root = null;
  rootMargin = "";
  thresholds = [];
  constructor(callback: IntersectionObserverCallback) {
    this.callback = callback;
  }
  observe(target: Element) {
    this.callback(
      [{ isIntersecting: true, target } as IntersectionObserverEntry],
      this as unknown as IntersectionObserver,
    );
  }
  disconnect() {}
  unobserve() {}
  takeRecords() { return []; }
} as unknown as typeof IntersectionObserver;

afterEach(() => {
  cleanup();
});
