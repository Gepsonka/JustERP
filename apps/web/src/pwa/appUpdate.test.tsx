import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { renderWithProviders } from "../test/render.js";
import { postponeUpdate, startServiceWorker } from "./appUpdate.js";
import { GET_BUILD_ID, SKIP_WAITING } from "./messages.js";
import { UpdatePrompt } from "./UpdatePrompt.js";

/** A worker of one build that answers the page's questions. */
class FakeWorker extends EventTarget {
  state = "installing";
  readonly received: unknown[] = [];
  constructor(readonly build: string) {
    super();
  }
  postMessage(message: unknown, ports: MessagePort[] = []): void {
    this.received.push(message);
    if (message === GET_BUILD_ID) ports[0]?.postMessage(this.build);
  }
}

class FakeRegistration extends EventTarget {
  active: FakeWorker | null = null;
  waiting: FakeWorker | null = null;
  installing: FakeWorker | null = null;
  readonly update = vi.fn(() => Promise.resolve());

  /** What the browser does when it finds a changed worker script. */
  install(worker: FakeWorker): void {
    this.installing = worker;
    this.dispatchEvent(new Event("updatefound"));
    worker.state = "installed";
    this.installing = null;
    this.waiting = worker;
    worker.dispatchEvent(new Event("statechange"));
  }
}

let registration: FakeRegistration;
let container: EventTarget & { controller: FakeWorker | null };
const register = vi.fn();

async function startPage(): Promise<void> {
  renderWithProviders(<UpdatePrompt />);
  await act(() => startServiceWorker());
}

beforeEach(() => {
  registration = new FakeRegistration();
  register.mockReset().mockResolvedValue(registration);
  container = Object.assign(new EventTarget(), { controller: null, register });
  Object.defineProperty(navigator, "serviceWorker", { value: container, configurable: true });
  const meta = document.createElement("meta");
  meta.name = "justerp-build";
  meta.content = "build-1";
  document.head.append(meta);
});

afterEach(() => {
  Reflect.deleteProperty(navigator, "serviceWorker");
  document.querySelector('meta[name="justerp-build"]')?.remove();
  // The notice lives as long as the page, which all tests here share.
  act(postponeUpdate);
});

describe("app updates", () => {
  it("never lets the browser reuse a cached worker script", async () => {
    await startPage();
    expect(register).toHaveBeenCalledWith("/sw.js", { updateViaCache: "none" });
  });

  it("asks before replacing an open, older page, and lets the user postpone", async () => {
    registration.active = new FakeWorker("build-1");
    await startPage();
    const next = new FakeWorker("build-2");

    act(() => registration.install(next));

    expect(await screen.findByText("A new version is available")).toBeInTheDocument();
    expect(next.received).not.toContain(SKIP_WAITING);
    await userEvent.setup().click(screen.getByRole("button", { name: "Later" }));
    expect(screen.queryByText("A new version is available")).not.toBeInTheDocument();
    expect(next.received).not.toContain(SKIP_WAITING);
  });

  it("reloads once, and only after the new worker took over", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reload = vi.fn();
    vi.stubGlobal("location", { reload });
    registration.active = new FakeWorker("build-1");
    await startPage();
    const next = new FakeWorker("build-2");
    act(() => registration.install(next));
    await screen.findByText("A new version is available");
    fireEvent.click(screen.getByRole("button", { name: "Reload" }));

    expect(next.received).toContain(SKIP_WAITING);
    expect(reload).not.toHaveBeenCalled();
    act(() => {
      container.dispatchEvent(new Event("controllerchange"));
    });
    expect(reload).toHaveBeenCalledOnce();
    // The fallback for a silent worker must not ask to reload again.
    act(() => {
      vi.advanceTimersByTime(10_000);
    });
    expect(reload).toHaveBeenCalledOnce();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("switches silently when the page itself is already the new version", async () => {
    registration.active = new FakeWorker("build-0");
    const own = new FakeWorker("build-1");
    registration.waiting = own;
    await startPage();

    await waitFor(() => expect(own.received).toContain(SKIP_WAITING));
    expect(screen.queryByText("A new version is available")).not.toBeInTheDocument();
  });

  it("says nothing on the first visit", async () => {
    await startPage();
    const first = new FakeWorker("build-1");
    act(() => registration.install(first));
    expect(first.received).toEqual([]);
    expect(screen.queryByText("A new version is available")).not.toBeInTheDocument();
  });

  it("tells a tab that another tab switched to the new version", async () => {
    registration.active = new FakeWorker("build-1");
    await startPage();

    container.controller = new FakeWorker("build-2");
    act(() => {
      container.dispatchEvent(new Event("controllerchange"));
    });

    expect(await screen.findByText("A new version is available")).toBeInTheDocument();
  });

  it("reminds a tab after Later, also when another tab made the switch", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    registration.active = new FakeWorker("build-1");
    await startPage();
    container.controller = new FakeWorker("build-2");
    act(() => {
      container.dispatchEvent(new Event("controllerchange"));
    });
    await screen.findByText("A new version is available");
    act(postponeUpdate);
    expect(screen.queryByText("A new version is available")).not.toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(30 * 60 * 1000);
    });

    expect(await screen.findByText("A new version is available")).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("looks for a new version when the app comes back to the foreground", async () => {
    await startPage();
    document.dispatchEvent(new Event("visibilitychange"));
    expect(registration.update).toHaveBeenCalled();
  });
});
