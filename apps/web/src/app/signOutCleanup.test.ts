import { I18nProvider, hasUnsavedChanges, useUiStore, useUnsavedChanges } from "@justerp/engine";
import { useLinkLabel } from "@justerp/ui";
import { QueryClient } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { applyTenantTheme } from "../theme/tenantTheme.js";
import { PENDING_SIGN_OUT_KEY } from "./pendingSignOut.js";
import { clearUserTraces } from "./signOutCleanup.js";

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("clearUserTraces", () => {
  it("drops loaded records, also those of a request still under way", async () => {
    const client = new QueryClient();
    client.setQueryData(["resource", "crm.Customer"], { items: [{ id: "secret" }] });
    let answer: (value: string) => void = () => undefined;
    const late = client
      .query({
        queryKey: ["late"],
        queryFn: () => new Promise<string>((resolve) => (answer = resolve)),
      })
      .catch(() => undefined);

    await clearUserTraces(client);
    answer("secret");
    await late;

    expect(client.getQueryCache().getAll()).toEqual([]);
  });

  it("forgets the names of linked records", async () => {
    const title = (loaded: string) =>
      renderHook(() => useLinkLabel("customer-1", () => Promise.resolve(loaded)), {
        wrapper: I18nProvider,
      }).result;
    const seen = title("Secret Ltd");
    await waitFor(() => expect(seen.current).toBe("Secret Ltd"));

    await clearUserTraces(new QueryClient());

    expect(title("Not available").current).toBe("…");
  });

  it("removes the company theme and per-user choices, keeps the device's mode and language", async () => {
    const storage = window.localStorage;
    storage.setItem("justerp-tenant-theme:tenant-1", "{}");
    storage.setItem("justerp-last-tenant", "tenant-1");
    storage.setItem("justerp:activity-open:user-1", "1");
    storage.setItem("justerp.record-view:tenant-1:user-1:crm.Customer", "kanban");
    storage.setItem("justerp-theme", "dark");
    storage.setItem("justerp-language", "hu");
    // Without it, a reload would sign the person in again.
    storage.setItem(PENDING_SIGN_OUT_KEY, "1");
    storage.setItem("another-app", "x");
    applyTenantTheme(":root { --card: red }", "acme");
    useUiStore.getState().pushToast({ title: "Saved ORD-1", variant: "success" });

    await clearUserTraces(new QueryClient());

    expect(Object.keys(storage).sort()).toEqual([
      "another-app",
      "justerp-language",
      PENDING_SIGN_OUT_KEY,
      "justerp-theme",
    ]);
    expect(document.documentElement.dataset.brand).toBeUndefined();
    expect(document.getElementById("justerp-tenant-theme")).toHaveTextContent("");
    expect(useUiStore.getState().toasts).toEqual([]);
  });

  it("lets go of unsaved input, so that the next user is not asked about it", async () => {
    renderHook(() => useUnsavedChanges(true));
    expect(hasUnsavedChanges()).toBe(true);
    await clearUserTraces(new QueryClient());
    expect(hasUnsavedChanges()).toBe(false);
  });

  it("deletes the app's stored files, but not the offline page or other apps' files", async () => {
    const stored: Record<string, string[]> = {
      "justerp-static-1": ["/offline.html", "/assets/index-D5LYr9Bi.js"],
      "another-app": ["/theirs.js"],
    };
    vi.stubGlobal("caches", {
      keys: () => Promise.resolve(Object.keys(stored)),
      open: (name: string) =>
        Promise.resolve({
          keys: () =>
            Promise.resolve((stored[name] ?? []).map((path) => ({ url: `https://erp${path}` }))),
          delete: ({ url }: { url: string }) => {
            stored[name] = (stored[name] ?? []).filter((path) => !url.endsWith(path));
            return Promise.resolve(true);
          },
        }),
    });

    await clearUserTraces(new QueryClient());

    expect(stored).toEqual({
      "justerp-static-1": ["/offline.html"],
      "another-app": ["/theirs.js"],
    });
  });
});
