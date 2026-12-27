import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, expect, it, vi } from "vitest"
import { deleteAnswerFeedback, saveAnswerFeedback } from "@/api/answer-feedback"
import i18n from "@/i18n"
import { installBrowserStubs } from "@/test/browserStubs"
import { AgentSessionMessages } from "../AgentSessionMessages"
import { AnswerFeedbackControl } from "./AnswerFeedbackControl"

vi.mock("@/api/answer-feedback", () => ({
  saveAnswerFeedback: vi.fn(),
  deleteAnswerFeedback: vi.fn(),
}))

const answer = { threadId: "thread", messageId: 42 }
const button = (name: string) => screen.getByRole("button", { name })
const click = (name: string) => fireEvent.click(button(name))
const closed = () => waitFor(() => expect(screen.queryByRole("dialog")).toBeNull())

beforeEach(async () => {
  installBrowserStubs()
  await i18n.changeLanguage("en")
  vi.mocked(saveAnswerFeedback).mockImplementation(async (_thread, _message, value) => value)
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.resetAllMocks()
})

it("only sends the confirmed rating and comments and restores the editable reasons", async () => {
  render(<AnswerFeedbackControl {...answer} initial={null} />)
  click("Helpful answer")
  expect(screen.getByText(/Administrators will only see/)).toBeTruthy()
  click("Solved my problem")
  click("Fast and efficient")
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "  Thanks  " } })
  expect(saveAnswerFeedback).not.toHaveBeenCalled()
  click("Submit feedback")
  await closed()
  expect(saveAnswerFeedback).toHaveBeenCalledWith("thread", 42, {
    rating: "like", reason: "Solved my problem; Fast and efficient\n\nThanks",
  })
  expect(button("Helpful answer").getAttribute("aria-pressed")).toBe("true")
  click("Helpful answer")
  expect(button("Fast and efficient").getAttribute("aria-pressed")).toBe("true")
  expect(screen.getByDisplayValue("Thanks")).toBeTruthy()
  click("Cancel")
  await closed()
  expect(saveAnswerFeedback).toHaveBeenCalledTimes(1)
})

it("supports changing the rating without reusing unrelated text and withdrawing the new rating", async () => {
  render(<AnswerFeedbackControl {...answer} initial={{ rating: "like", reason: "Previous comment" }} />)
  click("Unhelpful answer")
  expect(screen.queryByDisplayValue("Previous comment")).toBeNull()
  click("Update feedback")
  await closed()
  expect(saveAnswerFeedback).toHaveBeenCalledWith("thread", 42, { rating: "dislike", reason: "" })
  expect(button("Unhelpful answer").getAttribute("aria-pressed")).toBe("true")
  click("Unhelpful answer")
  click("Withdraw feedback")
  await closed()
  expect(deleteAnswerFeedback).toHaveBeenCalledWith("thread", 42)
  expect(button("Unhelpful answer").getAttribute("aria-pressed")).toBe("false")
})

it("checks combined length, prevents duplicate submissions and preserves failed drafts", async () => {
  vi.mocked(saveAnswerFeedback).mockRejectedValueOnce(new Error("offline"))
  render(<AnswerFeedbackControl {...answer} initial={null} />)
  click("Unhelpful answer")
  click("Lost context")
  const comments = "😀".repeat(2000)
  fireEvent.change(screen.getByRole("textbox"), { target: { value: comments } })
  expect(screen.getByRole("alert").textContent).toMatch(/2,000/)
  expect(button("Submit feedback").hasAttribute("disabled")).toBe(true)
  click("Lost context")
  expect(screen.getByText("2000/2000")).toBeTruthy()
  click("Submit feedback")
  expect(button("Submit feedback").hasAttribute("disabled")).toBe(true)
  expect((await screen.findByRole("alert")).textContent).toMatch(/draft/)
  expect(screen.getByDisplayValue(comments)).toBeTruthy()
  click("Submit feedback")
  await closed()
  expect(saveAnswerFeedback).toHaveBeenCalledTimes(2)
})

it("only mounts a control for a persisted answer that the server marked eligible", () => {
  const props = { currentRunId: "run", threadId: "thread", active: false, waiting: false, status: "completed" }
  const messages = (canRate: boolean) => [{
    type: "ai" as const,
    payload: { type: "text" as const, event: {
      run: { run_id: "run", status: "completed" }, message_id: 42, content: "private",
      can_rate: canRate, feedback: { rating: "like", reason: "helpful" },
    } },
  }]
  const view = render(<AgentSessionMessages {...props} messages={messages(false)} />)
  expect(screen.queryByRole("button", { name: "Helpful answer" })).toBeNull()
  view.rerender(<AgentSessionMessages {...props} active messages={messages(true)} />)
  expect(screen.queryByRole("button", { name: "Helpful answer" })).toBeNull()
  view.rerender(<AgentSessionMessages {...props} messages={messages(true)} />)
  expect(button("Helpful answer").getAttribute("aria-pressed")).toBe("true")
})
