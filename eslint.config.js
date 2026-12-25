// Lint settings for the page's modules (static/js): unused names only.
// Run: npx eslint@9 static/js
export default [
  {
    files: ["static/js/**/*.js"],
    languageOptions: {ecmaVersion: 2023, sourceType: "module"},
    rules: {"no-unused-vars": ["error", {args: "none", caughtErrors: "none"}]},
  },
];
