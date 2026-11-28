import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import local from "../src/currency_places.json";

describe("currency places", () => {
  it("keeps the engine copy in parity with the kernel table", () => {
    const kernel = JSON.parse(
      readFileSync(
        resolve(__dirname, "../../erp-core/src/erp_core/i18n/currency_places.json"),
        "utf8",
      ),
    );
    expect(local).toEqual(kernel);
  });
});
