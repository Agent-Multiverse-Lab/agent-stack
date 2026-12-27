import { useState } from "react"
import { Check, Copy } from "lucide-react"

import { Button } from "@/components/ui/button"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTranslation } from "@/i18n"

const endpoints = [
  ["GET", "/agent", "Show the bound agent"],
  ["POST", "/sessions", "Start a session"],
  ["GET", "/sessions", "List this user’s sessions"],
  ["POST", "/sessions/{session_id}/inputs", "Submit plain text"],
  ["GET", "/sessions/{session_id}/inputs/{input_id}", "Read the status, pending questions or final answer"],
  ["POST", "/sessions/{session_id}/inputs/{input_id}/answers", "Answer the current questions or review tool calls"],
]

const example = `import json, os, time, uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

base = os.environ["AM_BASE_URL"].rstrip("/") + "/api/app/v1"
headers = {
    "X-App-Key": os.environ["AM_APP_KEY"],
    "X-End-User-Id": os.environ["AM_END_USER_ID"],
    "Content-Type": "application/json",
}

def call(path, body=None):
    req = Request(base + path, headers=headers)
    if body is not None:
        req.add_header("Idempotency-Key", str(uuid.uuid4()))
        req.data = json.dumps(body).encode()
    for attempt in range(2):
        try:
            with urlopen(req, timeout=30) as response:
                return json.load(response)
        except HTTPError:
            raise
        except (URLError, TimeoutError, ConnectionError):
            if attempt:
                raise
            time.sleep(1)  # Retry the same request and key.

def review(pending):
    print(pending["source"], pending["name"])
    answers = {}
    for question in pending["questions"]:
        print(question.get("tool_name", ""), json.dumps(question["question"], ensure_ascii=False))
        choices = {}
        for index, option in enumerate(question["options"], 1):
            choices[str(index)] = option["value"]
            print(index, json.dumps(option, ensure_ascii=False))
        selected = input("Choose a number to continue, or press Enter to pause: ").strip()
        if selected not in choices:
            raise SystemExit("No answers sent. Review the pending request later.")
        answers[question["question_id"]] = choices[selected]
    return {"waitpoint_id": pending["waitpoint_id"], "answers": answers}

print(call("/agent"))
session = call("/sessions", {})
inputs = "/sessions/" + session["session_id"] + "/inputs"
receipt = call(inputs, {"text": "Hello"})
path = inputs + "/" + receipt["input_id"]
print("Check progress at", path)
for _ in range(60):
    result = call(path)
    if result["status"] == "requires_action":
        call(path + "/answers", review(result["pending_interaction"]))
        continue
    if result["status"] not in ("queued", "in_progress"):
        print(result)
        break
    time.sleep(2)
else:
    print("Still pending:", receipt)`

export function CopyValue({ value }: { value: string }) {
  const { t } = useTranslation()
  const [state, setState] = useState<"copied" | "failed" | null>(null)

  async function copy() {
    try {
      await navigator.clipboard.writeText(value)
      setState("copied")
    } catch {
      setState("failed")
    }
  }

  return (
    <div className="flex flex-wrap items-center gap-2">
      {state === "failed" && <span role="alert">{t("Select the text to copy it manually.")}</span>}
      <Button type="button" size="sm" variant="outline" onClick={copy}>
        {state === "copied" ? <Check /> : <Copy />}
        {t(state === "copied" ? "Copied to clipboard" : "Copy")}
      </Button>
    </div>
  )
}

export function AppApiExample() {
  const { t } = useTranslation()
  const [show, setShow] = useState(false)

  return (
    <section className="space-y-3 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">{t("App endpoints")}</h2>
        <Button type="button" variant="outline" aria-expanded={show} onClick={() => setShow(!show)}>
          {t(show ? "Hide Python example" : "Python example")}
        </Button>
      </div>
      <p className="text-muted-foreground">
        {t("Send X-App-Key and X-End-User-Id from your server. Use a unique Idempotency-Key for each POST and reuse it only for retries.")}
      </p>
      <p className="text-muted-foreground">
        {t("When action is required, show every choice and tool argument to the end user. Submit their answers with the current waitpoint ID, then poll the original input again.")}
      </p>
      {show && (
        <div className="space-y-3 rounded-lg bg-muted p-4">
          <p>{t("Set AM_BASE_URL to the server origin, AM_APP_KEY to the secret and AM_END_USER_ID to a registered ID. Sending a message uses model credits.")}</p>
          <CopyValue value={example} />
          <pre className="overflow-x-auto text-xs"><code>{example}</code></pre>
        </div>
      )}
      <Table>
        <TableHeader><TableRow>
          <TableHead>{t("HTTP method")}</TableHead><TableHead>{t("Endpoint path")}</TableHead><TableHead>{t("Purpose")}</TableHead>
        </TableRow></TableHeader>
        <TableBody>
          {endpoints.map(([method, path, description]) => (
            <TableRow key={method + path}>
              <TableCell className="font-mono text-xs">{method}</TableCell>
              <TableCell><code>/api/app/v1{path}</code></TableCell>
              <TableCell>{t(description)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </section>
  )
}
