import "@testing-library/jest-dom/vitest";
import { beforeEach } from "vitest";
import { signIn } from "./server.js";

beforeEach(() => signIn());
