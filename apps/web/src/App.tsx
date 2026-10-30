import type { JSX } from "react";
import { WidgetGallery } from "./gallery.js";

export function App(): JSX.Element {
  if (typeof window !== "undefined" && new URLSearchParams(window.location.search).has("gallery")) {
    return <WidgetGallery />;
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
