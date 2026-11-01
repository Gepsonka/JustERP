// Minimal `import.meta` typing for this package (it does not depend on
// `vite/client`). Shapes mirror vite/client so the two merge cleanly if those
// types are ever added: `env` carries the flag this package reads, `glob`
// the lazy catalog loader shape the bundler provides.
interface ImportMetaEnv {
  readonly DEV: boolean;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
  glob<T = unknown>(pattern: string): Record<string, () => Promise<T>>;
}
