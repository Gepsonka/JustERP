/**
 * The list of run-time modules as the API really sends it (issue #637).
 *
 * `frontendModulesAnswer.json` is recorded from the API, whose tests compare it with what the
 * server answers now (`apps/api/tests/test_frontend_modules.py`). A name changed on either
 * side fails one of the two: a list written by hand here let `key_id` drift from `keyId`,
 * and no signed module loaded.
 */
import { describe, expect, it } from "vitest";
import { loadRuntimeModules, parseFrontendModulesResponse } from "../src/runtime-modules.js";
import recorded from "./frontendModulesAnswer.json";

describe("the module list the API sends", () => {
  it("is read whole, without a field lost or filled in", () => {
    expect(parseFrontendModulesResponse(recorded.answer)).toEqual(recorded.answer);
  });

  it("names a bundle that loads, its signature verified with the key sent along", async () => {
    const { modules, signing } = parseFrontendModulesResponse(recorded.answer);
    const { loaded, failures } = await loadRuntimeModules(modules, [], signing, {
      fetchBundleSource: () => Promise.resolve(new TextEncoder().encode(recorded.entry_source)),
      importBundle: () => Promise.resolve({ default: { name: "t99" } }),
      sharedVersions: recorded.answer.modules[0]?.shared ?? {},
    });
    expect(failures).toEqual([]);
    expect(loaded.map((info) => info.module)).toEqual(["t99"]);
  });
});
