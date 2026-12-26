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
    // The pages of the modules built into the app use classes of their own.
    "../../modules/*/frontend/src/**/*.{ts,tsx}",
    "!./src/**/*.test.{ts,tsx}",
    "!./src/test/**",
  ],
};
