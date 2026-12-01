import type * as Preset from "@docusaurus/preset-classic";
import type { Config, Plugin } from "@docusaurus/types";

// elkjs (via @mermaid-js/layout-elk) calls require.resolveWeak at module
// scope, which does not exist in the Node SSR bundle. No page uses an ELK
// layout; alias it to an empty module on the server so SSR can render.
// The client bundle keeps the real package for future ELK diagrams.
function ssrElkStub(): Plugin {
  return {
    name: "ssr-elk-stub",
    configureWebpack(_config, isServer) {
      if (isServer) {
        return { resolve: { alias: { "@mermaid-js/layout-elk": false } } };
      }
      return {};
    },
  };
}

const config: Config = {
  title: "JustERP docs",
  // Deployed to GitHub Pages by .github/workflows/docs-deploy.yml, which
  // sets DOCS_URL/DOCS_BASE_URL from the repository (owner + name), so the
  // same config serves local preview (`pnpm start`) and Pages hosting.
  url: process.env.DOCS_URL ?? "https://justerp.example.com",
  baseUrl: process.env.DOCS_BASE_URL ?? "/",
  favicon: "img/favicon.ico",
  organizationName: "justerp",
  projectName: "justerp",
  onBrokenLinks: "throw",
  onBrokenAnchors: "throw",
  markdown: {
    format: "detect",
    mermaid: true,
    hooks: {
      onBrokenMarkdownLinks: "throw",
    },
  },
  presets: [
    [
      "classic",
      {
        docs: false,
        blog: false,
      } satisfies Preset.Options,
    ],
  ],
  themes: ["@docusaurus/theme-mermaid"],
  plugins: [
    ssrElkStub,
    [
      "@docusaurus/plugin-content-docs",
      {
        id: "internal",
        path: "internal",
        routeBasePath: "internal",
        sidebarPath: "./sidebars-internal.ts",
      },
    ],
    [
      "@docusaurus/plugin-content-docs",
      {
        id: "public",
        path: "public",
        routeBasePath: "/",
        sidebarPath: "./sidebars-public.ts",
      },
    ],
    [
      "@docusaurus/plugin-content-docs",
      {
        id: "root",
        // Rendered from a git-ignored staging copy, synced from the repo
        // root by `scripts/copy-root-docs.mjs` (see the build/start scripts).
        path: "root-docs",
        routeBasePath: "root",
        sidebarPath: "./sidebars-root.ts",
      },
    ],
  ],
  themeConfig: {
    navbar: {
      title: "JustERP docs",
      items: [
        {
          type: "doc",
          docsPluginId: "public",
          docId: "index",
          position: "left",
          label: "User docs",
        },
        {
          type: "doc",
          docsPluginId: "internal",
          docId: "index",
          position: "left",
          label: "Internal",
        },
        {
          type: "doc",
          docsPluginId: "root",
          docId: "ARCHITECTURE",
          position: "left",
          label: "Architecture",
        },
      ],
    },
  },
};

export default config;
