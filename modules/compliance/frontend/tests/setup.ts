import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";
import { beforeEach } from "vitest";
import { signIn } from "./server.js";

// A busy machine needs more than the default second. Vitest's own limit is 5 s: a wait
// that ends before it says what is missing.
configure({ asyncUtilTimeout: 4000 });

beforeEach(() => signIn());
