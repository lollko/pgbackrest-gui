// ESLint pre frontend (dashboard/app/static/js) — CI job lint-frontend.
// Súbory sú klasické <script> (nie moduly), zdieľajú globály z CDN a common.js.
import js from "@eslint/js";
import globals from "globals";

export default [
  js.configs.recommended,
  {
    files: ["app/static/js/**/*.js"],
    languageOptions: {
      ecmaVersion: 2022,
      sourceType: "script",
      globals: { ...globals.browser, Vue: "readonly", bootstrap: "readonly", Chart: "readonly", pbr: "readonly" },
    },
    rules: {
      "no-unused-vars": ["error", { args: "after-used" }],
      "eqeqeq": ["error", "always", { null: "ignore" }],
      "no-var": "error",
      "prefer-const": "error",
      "no-shadow": "error",
      "no-empty": "error",
    },
  },
];
