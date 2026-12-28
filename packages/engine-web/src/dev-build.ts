/**
 * Whether this is a development build, for code of a shared package or a module frontend.
 *
 * esbuild builds those packages into the shared modules that a production app loads (issue 67),
 * and there `import.meta.env` is undefined: reading `.DEV` from it directly throws, which took
 * down every page that named an unknown icon (issue 622). The lint rule in `eslint.config.js`
 * refuses `import.meta.env` anywhere else.
 */
export function isDevBuild(): boolean {
  // eslint-disable-next-line no-restricted-syntax -- the one safe reading of the flag
  return (import.meta as { env?: { DEV?: boolean } }).env?.DEV === true;
}
