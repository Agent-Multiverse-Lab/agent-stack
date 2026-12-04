import { Linter } from "eslint"
import assert from "node:assert/strict"
import { describe, it } from "node:test"
import tseslint from "typescript-eslint"
import repository from "./repository-rules.js"

function cases(values, check) {
  for (const value of values) it(value, () => check(value))
}

function lint(rule, code) {
  const messages = new Linter().verify(code, [{
    files: ["**/*.tsx"],
    languageOptions: { parser: tseslint.parser, parserOptions: { ecmaFeatures: { jsx: true } } },
    plugins: { repository },
    rules: { [`repository/${rule}`]: "error" }
  }], { filename: "src/components/ui/example.tsx" })
  assert.ok(messages.every(message => message.ruleId === `repository/${rule}`), JSON.stringify(messages))
  return messages
}

describe("UI ownership boundary", () => {
  cases([
    'import { Button } from "./button"',
    'import { cn } from "cn"',
    'import { cn } from "@/lib/utils"',
    'export { Button } from "@/components/ui/button"',
    'const uri = "https://example.com"',
    'function example(fetch) { return fetch() }'
  ], code => assert.deepEqual(lint("ui-boundary", code), []))

  cases([
    'import { client } from "@/api/client"',
    'import type { Message } from "../../pages/chat/types"',
    'export { useAuth } from "@/context/AuthContext"',
    'export * from "@/components/common/Brand"',
    'const load = () => import("@/pages/chat/ChatPage")',
    'const client = require("../../api/client")',
    'type Response = import("@/api/client").Response',
    'fetch("/api/thread")',
    'window.fetch("/api/thread")',
    'globalThis["fetch"]("/api/thread")',
    'new XMLHttpRequest()',
    'new WebSocket("ws://localhost")',
    'new window.EventSource("/events")'
  ], code => assert.equal(lint("ui-boundary", code).length, 1))
})

describe("semantic theme colors", () => {
  cases([
    'const view = <div className="bg-primary text-primary-foreground hover:bg-primary-hover border-border" />',
    'const view = <div className="text-sm dark:hidden bg-[url(/image.png)] w-[40px]" />',
    'const view = <div className="text-[length:var(--size)] bg-[var(--panel)]" />',
    'const view = <div style={{ color: "var(--primary)" }} />',
    'const view = <div style={{ color: `var(--primary)` }} />',
    'const value = "#reference"',
    'const view = <div className="[&:hover]:bg-accent" />',
    'const view = <div className="dark:bg-cover dark:shadow-lg dark:text-sm dark:border-0" />',
    'const view = <div className="dark:text-[length:var(--size)] dark:bg-[url(/dark.png)]" />'
  ], code => assert.deepEqual(lint("semantic-colors", code), []))

  cases([
    'const view = <div className="bg-blue-500" />',
    'const view = <div className="hover:text-[#123456]" />',
    'const view = <div className="bg-[rgb(0,0,0)]" />',
    'const view = <div className="dark:bg-primary" />',
    'const view = <div className="[&:hover]:dark:text-foreground" />',
    'const view = <div className="bg-white/50" />',
    'const view = <div className={active ? "bg-[#fff]" : "bg-card"} />',
    'const view = <div className={`rounded bg-[#fff] ${extra}`} />',
    'const view = <div style={{ color: "#123456" }} />',
    'const view = <div style={{ color: `#123456` }} />',
    'const view = <div className={`bg-[#123456]`} />',
    'const view = <div className="text-[color:rgb(0,0,0)]" />'
  ], code => assert.equal(lint("semantic-colors", code).length, 1))
})

const buttonImport = 'import { Button as Action } from "@/components/ui/button"; import { X, Menu } from "lucide-react"; '
describe("icon Button accessible names", () => {
  cases([
    '<Action size="icon" aria-label="Close"><X /></Action>',
    '<Action size="icon-sm" aria-labelledby="label"><X /></Action>',
    '<Action size="icon" aria-label={t("Close")}><X /></Action>',
    '<Action size="icon"><span className="sr-only">Close</span><X /></Action>',
    '<Action size="icon">{t("Close")}</Action>',
    '<Trigger render={<Action size="icon" />} aria-label="Open"><Menu /></Trigger>',
    '<Trigger render={<Action size="icon" />}><span className="sr-only">Open</span></Trigger>',
    '<Action>Save</Action>',
    '<Action><X />Close</Action>',
    '<Action><CustomLabel /></Action>',
    '<Action><X /><span>Close</span></Action>',
    '<Action aria-label="Close"><X /></Action>',
    '<Action size="icon" aria-label="Close">{active && "Close"}<X /></Action>',
    '<Action><X />{active ? "Close" : "Open"}</Action>',
    '<Trigger render={<Action />} aria-label="Open"><Menu /></Trigger>'
  ], jsx => assert.deepEqual(lint("icon-button-name", buttonImport + jsx), []))

  cases([
    '<Action size="icon"><X /></Action>',
    '<Action size="icon-xs" aria-label=""><X /></Action>',
    '<Action size="icon" aria-label={undefined}><X /></Action>',
    '<Action size="icon"><span aria-hidden="true">Close</span><X /></Action>',
    '<Action size="icon">{/* Close */}<X /></Action>',
    '<Tooltip content="Close"><Action size="icon"><X /></Action></Tooltip>',
    '<Trigger render={<Action size="icon" />}><Menu /></Trigger>',
    '<Action size="icon">{active ? <X /> : <Menu />}</Action>',
    '<Action size="icon">{active && <X />}</Action>',
    '<Action size="icon">{active ? "Close" : <X />}</Action>',
    '<Action><X /></Action>',
    '<Action><svg><path d="M0 0" /></svg></Action>',
    '<Action><span><X /></span></Action>',
    '<Action>{active ? <X /> : <Menu />}</Action>',
    '<Action>{active && <X />}</Action>',
    '<Action size="icon">{active && "Close"}</Action>',
    '<Action size="icon">{active || "Close"}</Action>',
    '<Trigger render={<Action />}><Menu /></Trigger>'
  ], jsx => assert.equal(lint("icon-button-name", buttonImport + jsx).length, 1))

  it("checks namespace imports", () => {
    assert.equal(lint("icon-button-name", 'import * as UI from "@/components/ui/button"; <UI.Button size="icon"><X /></UI.Button>').length, 1)
    assert.equal(lint("icon-button-name", 'import * as UI from "@/components/ui/button"; import * as Icons from "lucide-react"; <UI.Button><Icons.X /></UI.Button>').length, 1)
    assert.equal(lint("icon-button-name", 'import { Button } from "@/components/ui/button"; import { X as CloseIcon } from "lucide-react"; <Button><CloseIcon /></Button>').length, 1)
  })
})
