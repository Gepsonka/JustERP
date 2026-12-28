/**
 * Runtime modules that crashed while showing something and were switched off, with the route
 * paths they had. Kept until the app is reloaded: their pages say what happened instead of
 * "not found", and loading the tenant's modules again leaves them alone.
 */
export const crashedModules = new Map<string, readonly string[]>();
