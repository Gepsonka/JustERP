/** The identity pool keeps a connection, so a quiet spell costs nobody a wait. */
import { createServer, Socket, type AddressInfo, type Server } from "node:net";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CONNECT_TIMEOUT_MS, createIdentityPool, identityPoolConfig } from "../src/database.ts";

const servers: Server[] = [];

/** Just enough of Postgres to accept a connection and answer `select 1`. */
async function fakePostgres(): Promise<{ url: string; connections: () => number }> {
  let connections = 0;
  const ready = Buffer.from([0x5a, 0, 0, 0, 5, 0x49]);
  const loggedIn = Buffer.from([0x52, 0, 0, 0, 8, 0, 0, 0, 0]);
  const done = Buffer.concat([Buffer.from([0x43, 0, 0, 0, 13]), Buffer.from("SELECT 1\0")]);
  const server = createServer((socket: Socket) => {
    connections += 1;
    let greeted = false;
    socket.on("data", (data) => {
      if (!greeted) {
        greeted = true;
        socket.write(Buffer.concat([loggedIn, ready]));
      } else if (data[0] === 0x51) {
        socket.write(Buffer.concat([done, ready]));
      }
    });
    socket.on("error", () => undefined);
  });
  servers.push(server);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `postgresql://erp_auth@127.0.0.1:${port}/identity`,
    connections: () => connections,
  };
}

afterEach(() => {
  for (const server of servers.splice(0)) server.close();
});

describe("createIdentityPool", () => {
  it("keeps its connection through a quiet spell", async () => {
    const database = await fakePostgres();
    const pool = createIdentityPool(database.url);
    // The pool's own idle limit, shortened so that the test does not wait 10 s.
    pool.options.idleTimeoutMillis = 20;
    await pool.query("select 1");
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(pool.idleCount).toBe(1);
    await pool.query("select 1");
    expect(database.connections()).toBe(1);
    await pool.end();
  });

  it("has the system check that the open connection is still there", async () => {
    const database = await fakePostgres();
    const keepAlive = vi.spyOn(Socket.prototype, "setKeepAlive");
    const pool = createIdentityPool(database.url);
    await pool.query("select 1");
    expect(keepAlive.mock.calls.map(([on]) => on)).toEqual([true]);
    keepAlive.mockRestore();
    await pool.end();
  });

  it("puts a limit on opening a connection", () => {
    expect(identityPoolConfig("postgresql://x").connectionTimeoutMillis).toBe(CONNECT_TIMEOUT_MS);
    expect(CONNECT_TIMEOUT_MS).toBeLessThan(15_000);
  });
});
