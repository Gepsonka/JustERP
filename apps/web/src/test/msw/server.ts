import { setupServer } from "msw/node";

/** Shared MSW server; each test file registers its handlers with `server.use(...)`. */
export const server = setupServer();
