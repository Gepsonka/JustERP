// Minimal `import.meta` typing for this package (it does not depend on
// `vite/client`). Shapes mirror vite/client so the two merge cleanly if those
// types are ever added: `glob` is the lazy catalog loader shape
// `@justerp/engine` sources rely on when compiled through this package.
interface ImportMeta {
  glob<T = unknown>(pattern: string): Record<string, () => Promise<T>>;
}
