import js from "@eslint/js"
import { globalIgnores } from "eslint/config"
import globals from "globals"
import tseslint from "typescript-eslint"
import reactHooks from "eslint-plugin-react-hooks"
import repository from "./lint/repository-rules.js"

export default [
  globalIgnores(["**/dist/**", "**/coverage/**"]),
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["**/*.{js,mjs,cjs,ts,mts,tsx}"],
    languageOptions: {
      globals: {
        ...globals.browser,
        ...globals.node
      },
      parserOptions: {
        sourceType: "module"
      }
    },
    rules: {
      "@typescript-eslint/no-explicit-any": "off",
      "@typescript-eslint/ban-ts-comment": "off",
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn"
    }
  },
  {
    files: ["src/**/*.{js,jsx,ts,tsx}"],
    ignores: ["src/components/ui/**/*.{js,jsx,ts,tsx}"],
    plugins: { repository },
    rules: {
      "repository/semantic-colors": "error",
      "repository/icon-button-name": "error",
      "no-restricted-syntax": [
        "error",
        ...[
          "button",
          "input",
          "textarea",
          "select",
          "option",
          "dialog",
          "details",
          "summary",
          "label",
          "table",
          "thead",
          "tbody",
          "tr",
          "th",
          "td"
        ].map((name) => ({
          selector: `JSXOpeningElement[name.name='${name}']`,
          message: `Use the shadcn/ui ${name} primitive instead of a native <${name}> element.`
        }))
      ]
    }
  },
  {
    files: ["src/components/ui/**/*.{ts,tsx}"],
    plugins: { repository },
    rules: { "repository/ui-boundary": "error" }
  },
  { plugins: { "react-hooks": reactHooks } }
]
