// Minimal `import.meta.env` typing for this package (it does not depend on
// `vite/client`). Shapes mirror vite/client so the two merge cleanly if those
// types are ever added: only `DEV` is declared here, the flag this package
// actually reads.
interface ImportMetaEnv {
  readonly DEV: boolean;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
