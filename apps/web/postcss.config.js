export default {
  plugins: {
    // Inlines the @import lines in src/index.css before Tailwind runs, so
    // @justerp/ui/base.css shares the Tailwind pipeline: its @layer base
    // rules sit next to the preflight reset, while the utilities layer
    // still wins over them. (Imports must stay first and consecutive.)
    "postcss-import": {},
    tailwindcss: {},
    autoprefixer: {},
  },
};
