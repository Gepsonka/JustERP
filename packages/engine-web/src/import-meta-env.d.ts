// Minimal `import.meta` typing for this package (it does not depend on
// `vite/client`). Shapes mirror vite/client so the two merge cleanly if those
// types are ever added: `glob` is the lazy catalog loader shape the bundler
// provides. `env` is left out on purpose: `isDevBuild` reads the flag.
interface ImportMeta {
  glob<T = unknown>(pattern: string): Record<string, () => Promise<T>>;
}
