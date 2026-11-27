import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { frontendRegistry } from "@justerp/engine";
import { registerDefaultWidgets } from "@justerp/ui";
import "./index.css";
import { App } from "./App.js";
import { frontendModules } from "./modules/index.js";
import { kernelFrontendModule } from "./kernelFrontend.js";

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
