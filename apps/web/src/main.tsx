import { frontendRegistry } from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import { App } from "./App.js";
import { kernelFrontendModule } from "./kernelFrontend.js";
import { frontendModules } from "./modules/index.js";
import { startServiceWorker } from "./pwa/appUpdate.js";
import { followSystemThemeColor } from "./theme/themeColor.js";

registerDefaultWidgets(frontendRegistry);
frontendRegistry.registerModule(kernelFrontendModule);
for (const mod of frontendModules) {
  frontendRegistry.registerModule(mod);
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: 1,
      staleTime: 30_000,
    },
  },
});

const root = document.getElementById("root");
if (!root) throw new Error("Missing #root element");
createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  </StrictMode>,
);

followSystemThemeColor();
// Development serves changing files under stable names, so only builds get a worker.
if (import.meta.env.PROD) void startServiceWorker();
