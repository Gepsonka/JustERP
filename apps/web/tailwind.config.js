import uiPreset from "@justerp/ui/tailwind-preset";

/** @type {import("tailwindcss").Config} */
export default {
  presets: [uiPreset],
  content: [
    "./index.html",
    "./src/**/*.{ts,tsx}",
    // Shared components carry Tailwind token classes; include their sources
    // so the app generates exactly the utilities they use.
    "../../packages/ui/src/**/*.{ts,tsx}",
    "!./src/**/*.test.{ts,tsx}",
    "!./src/test/**",
  ],
};
