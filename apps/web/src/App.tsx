import type { JSX } from "react";
import { Suspense, lazy } from "react";

/**
 * Development-only widget gallery (`?gallery`). The `lazy()` call itself
 * sits inside the statically-folded `import.meta.env.DEV` branch, so
 * production builds drop the dynamic `import()` entirely: the gallery code
 * and its fixtures never land in the production bundle. The `DEV` runtime
 * check keeps `?gallery` on the shell even if a dev-built asset is served.
 */
const DevGallery =
  import.meta.env.DEV === true
    ? lazy(() => import("./gallery.js").then((module) => ({ default: module.WidgetGallery })))
    : null;

function hasGalleryParam(): boolean {
  if (typeof window === "undefined") return false;
  return new URLSearchParams(window.location.search).has("gallery");
}

export function App(): JSX.Element {
  if (DevGallery !== null && import.meta.env.DEV && hasGalleryParam()) {
    return (
      <Suspense
        fallback={
          <main className="p-4 sm:p-8">
            <p className="text-muted-foreground">Loading widget gallery…</p>
          </main>
        }
      >
        <DevGallery />
      </Suspense>
    );
  }
  return (
    <main className="p-4 sm:p-8">
      <h1 className="text-2xl font-semibold tracking-tight">JustERP</h1>
      <p className="text-muted-foreground">
        Metadata-driven ERP shell. Renderer arrives in Phase 0.
      </p>
    </main>
  );
}
