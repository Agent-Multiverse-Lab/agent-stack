import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import "@/test/browserStubs";
import i18n from "@/i18n";
import { apiClient } from "@/api/client";
import { Button } from "@/components/ui/button";
import { HumanMessageSection } from "@/pages/chat/components/messages/HumanMessageSection";
import { AgentMessageComposer } from "@/pages/chat/components/AgentMessageComposer";

const baseProps = {
  draft: "",
  setDraft: vi.fn(),
  attachments: [],
  uploading: 0,
  running: false,
  disabled: false,
  modelId: "",
  models: [],
  modelsLoading: false,
  placement: "bottom" as const,
  selectModel: vi.fn(),
  upload: vi.fn(),
  removeAttachment: vi.fn(),
  submit: vi.fn(),
  cancel: vi.fn(),
};

afterEach(() => {
  cleanup();
  void i18n.changeLanguage("en");
  vi.clearAllMocks();
  vi.restoreAllMocks();
  vi.useRealTimers();
  Reflect.deleteProperty(window, "SpeechRecognition");
  Reflect.deleteProperty(window, "webkitSpeechRecognition");
});

describe("AgentMessageComposer", () => {
  it("offers public agents for a draft and shows a fixed identity in a session", () => {
    const selectAgent = vi.fn();
    const agents = ["Writer", "Reviewer"].map((name) => ({
      id: name.toLowerCase(), name, description: "", internal_only: false, enabled: true,
    }));
    const { rerender } = render(
      <AgentMessageComposer {...baseProps} agentId="writer" agents={agents} selectAgent={selectAgent} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Select agent" }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: "Reviewer" }));
    expect(selectAgent).toHaveBeenCalledWith("reviewer");
    expect(screen.queryByRole("menu")).toBeNull();
    rerender(<AgentMessageComposer {...baseProps} threadId="session" agentId="reviewer" />);
    expect(screen.queryByRole("button", { name: "Select agent" })).toBeNull();
    expect(screen.getByText("reviewer")).toBeTruthy();
  });

  it("opens the file picker from the action menu and uploads selected files", () => {
    const upload = vi.fn();
    const { container } = render(<AgentMessageComposer {...baseProps} upload={upload} />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    const openPicker = vi.spyOn(input, "click");

    fireEvent.click(screen.getByRole("button", { name: "Action menu" }));
    expect(screen.getByRole("searchbox", { name: "Search resources" })).toBeTruthy();
    fireEvent.click(screen.getByRole("menuitem", { name: /Add attachment/ }));
    expect(openPicker).toHaveBeenCalledOnce();

    const file = new File(["hello"], "notes.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [file] } });
    expect(upload).toHaveBeenCalledWith([file]);
  });

  it("searches public agents and links to the selected configuration", () => {
    const agents = ["Writer", "Reviewer"].map((name) => ({
      id: name.toLowerCase(), name, description: "", internal_only: false, enabled: true,
    }));
    render(<AgentMessageComposer {...baseProps} agents={agents} agentId="writer" selectAgent={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: "Select agent" }));
    const search = screen.getByRole("searchbox", { name: "Search agents" });
    fireEvent.change(search, { target: { value: "review" } });
    expect(screen.getAllByRole("menuitemradio")).toHaveLength(1);
    expect(screen.getByRole("menuitemradio", { name: "Reviewer" })).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "Agent management" }).getAttribute("href"))
      .toBe("/agent?tab=agents&agent=writer");
  });

  it("inserts grouped resources at the selection from the action menu without sending", () => {
    const mention = {
      files: [], sessions: [],
      knowledgeBases: [{ type: "knowledge" as const, value: "GIS Docs", label: "GIS Docs" }],
      skills: [{ type: "skill" as const, value: "review", label: "Review" }],
      agents: [{ type: "agent" as const, value: "writer", label: "Writer" }],
      mcps: [{ type: "mcp" as const, value: "maps", label: "Maps" }],
    };
    render(<AgentMessageComposer {...baseProps} draft="Read this now" mention={mention} />);
    const editor = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    editor.setSelectionRange(5, 10);
    fireEvent.click(screen.getByRole("button", { name: "Action menu" }));
    for (const name of ["GIS Docs", "Review", "Writer", "Maps"]) {
      expect(screen.getByRole("menuitem", { name })).toBeTruthy();
    }
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "gis" } });
    expect(screen.queryByRole("menuitem", { name: "Review" })).toBeNull();
    fireEvent.click(screen.getByRole("menuitem", { name: "GIS Docs" }));
    expect(baseProps.setDraft).toHaveBeenCalledWith('Read @knowledge:"GIS Docs" now');
    expect(baseProps.submit).not.toHaveBeenCalled();
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it.each([8, 10])("keeps an existing token intact when adding a reference at offset %s", (offset) => {
    const mention = {
      files: [], sessions: [], knowledgeBases: [], agents: [], mcps: [],
      skills: [{ type: "skill" as const, value: "new", label: "New skill" }],
    };
    render(<AgentMessageComposer {...baseProps} draft="@skill:abc" mention={mention} />);
    const editor = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    editor.setSelectionRange(offset, offset);
    fireEvent.click(screen.getByRole("button", { name: "Action menu" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "New skill" }));
    expect(baseProps.setDraft).toHaveBeenCalledWith("@skill:abc @skill:new ");
  });

  it("opens the shadcn action menu and closes it on Escape or outside click", () => {
    render(<AgentMessageComposer {...baseProps} />);

    fireEvent.click(screen.getByRole("button", { name: "Action menu" }));
    const menu = screen.getByRole("menu", { name: "Action menu" });
    expect(menu.className).toContain("w-(--anchor-width)");
    expect(menu.className).not.toContain("w-52");

    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Action menu" }));
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("menu")).toBeNull();
  });

  it("places context usage before the model control without submitting the draft", () => {
    const open = vi.fn();
    render(
      <AgentMessageComposer {...baseProps} draft="unsent"
        contextUsage={<Button type="button" onClick={open}>Usage</Button>} />,
    );
    const usage = screen.getByRole("button", { name: "Usage" });
    const model = screen.getByRole("button", { name: "Select model" });
    expect(usage.compareDocumentPosition(model) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(usage);
    expect(open).toHaveBeenCalledOnce();
    expect(baseProps.submit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("form"));
    expect(document.activeElement).toBe(screen.getByRole("textbox"));
  });

  it("marks file drops only while the composer can accept them", () => {
    const file = new File(["content"], "review.md");
    const transfer = { dataTransfer: { types: ["Files"], files: [file] } };
    const { rerender } = render(<AgentMessageComposer {...baseProps} />);
    const form = screen.getByRole("form");
    fireEvent.dragEnter(form, { dataTransfer: { types: ["text/plain"] } });
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.dragEnter(form, transfer);
    expect(screen.getByRole("status").textContent).toBe("Drop to upload attachments");
    fireEvent.dragLeave(form);
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.dragOver(form, transfer);
    fireEvent.drop(form, transfer);
    expect(screen.queryByRole("status")).toBeNull();
    expect(baseProps.upload).toHaveBeenCalledExactlyOnceWith([file]);

    rerender(<AgentMessageComposer {...baseProps} disabled />);
    fireEvent.dragOver(form, transfer);
    expect(screen.queryByRole("status")).toBeNull();
    fireEvent.drop(form, transfer);
    expect(baseProps.upload).toHaveBeenCalledOnce();
  });

  it("does not submit the final IME confirmation key or queue a pending upload", () => {
    const { rerender } = render(<AgentMessageComposer {...baseProps} draft="你好" />);
    const editor = screen.getByRole("textbox");
    fireEvent.keyDown(editor, { key: "Enter", keyCode: 229 });
    expect(baseProps.submit).not.toHaveBeenCalled();

    rerender(<AgentMessageComposer {...baseProps} draft="你好" running uploading={1} />);
    fireEvent.keyDown(editor, { key: "Enter" });
    fireEvent.submit(screen.getByRole("form"));
    expect(baseProps.submit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel response" }));
    expect(baseProps.cancel).toHaveBeenCalledOnce();
  });

  it("submits with Enter and preserves Shift+Enter for a new line", () => {
    const submit = vi.fn();
    render(
      <AgentMessageComposer {...baseProps} draft="Inspect this" submit={submit} />,
    );
    const editor = screen.getByRole("textbox", { name: "Message" });

    fireEvent.keyDown(editor, { key: "Enter", shiftKey: true });
    expect(submit).not.toHaveBeenCalled();

    fireEvent.keyDown(editor, { key: "Enter" });
    expect(submit).toHaveBeenCalledOnce();
  });

  it("keeps IME composition from submitting and cancels an active run", () => {
    const submit = vi.fn();
    const cancel = vi.fn();
    const { rerender } = render(
      <AgentMessageComposer {...baseProps} draft="你好" submit={submit} />,
    );
    const editor = screen.getByRole("textbox", { name: "Message" });

    fireEvent.compositionStart(editor);
    fireEvent.keyDown(editor, { key: "Enter" });
    expect(submit).not.toHaveBeenCalled();

    rerender(
      <AgentMessageComposer
        {...baseProps}
        draft="你好"
        running
        submit={submit}
        cancel={cancel}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel response" }));
    expect(cancel).toHaveBeenCalledOnce();
  });

  it("moves controls below a multiline draft", () => {
    render(<AgentMessageComposer {...baseProps} draft={"First\nSecond"} />);

    expect(
      screen
        .getByRole("form", { name: "Agent message composer" })
        .getAttribute("data-expanded"),
    ).toBe("true");
  });

  it("shrinks a long draft back to one line and resets after clearing", () => {
    const { rerender } = render(<AgentMessageComposer {...baseProps} />);
    const editor = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;
    const composer = screen.getByRole("form", { name: "Agent message composer" });
    // jsdom has no layout engine; supply the heights of rendered text.
    let contentHeight = 400;
    Object.defineProperty(editor, "scrollHeight", { get: () => contentHeight });

    rerender(<AgentMessageComposer {...baseProps} draft={"Long line\n".repeat(20)} />);
    expect(editor.style.height).toBe("200px");
    expect(editor.style.overflowY).toBe("auto");
    expect(composer.getAttribute("data-expanded")).toBe("true");

    contentHeight = 88;
    rerender(<AgentMessageComposer {...baseProps} draft={"One\nTwo\nThree"} />);
    expect(editor.style.height).toBe("88px");
    expect(editor.style.overflowY).toBe("hidden");

    contentHeight = 44;
    rerender(<AgentMessageComposer {...baseProps} draft="Short" />);
    expect(editor.style.height).toBe("44px");
    expect(composer.getAttribute("data-expanded")).toBe("false");

    contentHeight = 400;
    rerender(<AgentMessageComposer {...baseProps} draft={"Long line\n".repeat(20)} />);
    rerender(<AgentMessageComposer {...baseProps} draft="" />);
    expect(editor.style.height).toBe("44px");
    expect(editor.style.overflowY).toBe("hidden");
    expect(composer.getAttribute("data-expanded")).toBe("false");
  });

  it("uses native browser dictation and appends recognized speech", async () => {
    class FakeSpeechRecognition {
      continuous = false;
      interimResults = false;
      lang = "";
      onresult: ((event: {
        results: ArrayLike<{ 0: { transcript: string }; length: number }>;
      }) => void) | null = null;
      onend: (() => void) | null = null;
      onerror: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn();
      abort = vi.fn();

      constructor() {
        speechInstances.push(this);
      }
    }

    const speechInstances: FakeSpeechRecognition[] = [];

    Object.defineProperty(window, "SpeechRecognition", {
      configurable: true,
      value: FakeSpeechRecognition,
    });

    const setDraft = vi.fn();
    render(
      <AgentMessageComposer
        {...baseProps}
        draft="Existing"
        setDraft={setDraft}
      />,
    );
    const speech = speechInstances[0];

    fireEvent.click(screen.getByRole("button", { name: "Start dictation" }));
    expect(speech?.start).toHaveBeenCalledOnce();

    act(() => {
      speech?.onresult?.({
        results: [{ 0: { transcript: "spoken words" }, length: 1 }],
      });
    });
    expect(setDraft).toHaveBeenCalledWith("Existing spoken words");

    fireEvent.click(screen.getByRole("button", { name: "Stop dictation" }));
    expect(speech?.stop).toHaveBeenCalledOnce();

    await act(async () => {
      await i18n.changeLanguage("zh-CN");
    });
    expect(speech?.lang).toBe("zh-CN");
  });

  it("runs the spectrum sweep after selecting a different model", () => {
    const selectModel = vi.fn();
    render(
      <AgentMessageComposer
        {...baseProps}
        modelId="first"
        selectModel={selectModel}
        models={[
          {
            id: "first",
            model_id: "first",
            name: "First",
            provider: "test",
            provider_name: "Test",
            capabilities: ["chat"],
            is_available: true,
          },
          {
            id: "second",
            model_id: "second",
            name: "Second",
            provider: "test",
            provider_name: "Test",
            capabilities: ["chat"],
            is_available: true,
          },
        ]}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Select model" }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: /Second/ }));

    expect(selectModel).toHaveBeenCalledWith("second");
    expect(document.querySelector("[data-model-sweep]")).toBeTruthy();
  });

  it("opens the inline @ mention popup on typing @, filters candidates, and inserts mention tokens", () => {
    const setDraft = vi.fn();
    const submit = vi.fn();
    const mention = {
      files: [
        {
          type: "file" as const,
          value: "/workspace/report.md",
          label: "report.md",
          description: "/workspace/report.md",
        },
      ],
      knowledgeBases: [
        {
          type: "knowledge" as const,
          value: "GIS Docs",
          label: "GIS Docs",
          description: "Spatial reference docs",
        },
      ],
      agents: [
        {
          type: "agent" as const,
          value: "ResearchAgent",
          label: "Research Agent",
          description: "Deep research subagent",
        },
      ],
    };

    const { rerender } = render(
      <AgentMessageComposer
        {...baseProps}
        draft=""
        setDraft={setDraft}
        submit={submit}
        mention={mention}
      />,
    );

    expect(
      screen.queryByRole("button", { name: /Mention files, knowledge or agents/ }),
    ).toBeNull();

    const editor = screen.getByRole("textbox", {
      name: "Message",
    }) as HTMLTextAreaElement;

    fireEvent.change(editor, { target: { value: "Check @", selectionStart: 7 } });
    expect(setDraft).toHaveBeenLastCalledWith("Check @");

    rerender(
      <AgentMessageComposer
        {...baseProps}
        draft="Check @"
        setDraft={setDraft}
        submit={submit}
        mention={mention}
      />,
    );

    const listbox = screen.getByRole("listbox", { name: "Mention suggestions" });
    expect(listbox).toBeTruthy();
    expect(screen.getAllByRole("option")).toHaveLength(3);

    fireEvent.keyDown(editor, { key: "ArrowDown" });
    fireEvent.keyDown(editor, { key: "Enter" });

    expect(submit).not.toHaveBeenCalled();
    expect(setDraft).toHaveBeenLastCalledWith('Check @knowledge:"GIS Docs" ');
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("inserts an explicit skill reference without adding its contents to the user message", () => {
    const setDraft = vi.fn();
    const mention = {
      knowledgeBases: [], agents: [],
      skills: [{ type: "skill" as const, value: "data-check", label: "data-check", description: "Check data" }],
    };
    const props = { ...baseProps, mention, setDraft };
    const { rerender } = render(<AgentMessageComposer {...props} />);
    const editor = screen.getByRole("textbox", { name: "Message" });
    fireEvent.change(editor, { target: { value: "@data", selectionStart: 5 } });
    rerender(<AgentMessageComposer {...props} draft="@data" />);
    fireEvent.click(screen.getByRole("option", { name: /data-check/ }));
    expect(setDraft).toHaveBeenLastCalledWith("@skill:data-check ");
  });

  it("copies the original question with mentions intact and skips empty attachment captions", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
    try {
      const content = "Read @file:/workspace/report.md";
      const view = render(<HumanMessageSection content={content} attachments={[]} />);
      fireEvent.click(screen.getByRole("button", { name: "Copy message" }));
      expect(writeText).toHaveBeenCalledExactlyOnceWith(content);
      expect(await screen.findByRole("button", { name: "Message copied" })).toBeTruthy();
      view.rerender(<HumanMessageSection content="" attachments={[]} />);
      expect(screen.queryByRole("button")).toBeNull();
    } finally {
      Reflect.deleteProperty(navigator, "clipboard");
    }
  });

  it("suggests recent sessions, excludes the active thread and shows only the title in history", async () => {
    const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue([
      { thread_id: "active", title: "Current conversation" },
      { thread_id: "other", title: 'Research "report" 2026' },
    ]);
    const mention = { files: [], knowledgeBases: [], skills: [], agents: [], mcps: [] };
    const { unmount } = render(
      <AgentMessageComposer {...baseProps} draft="Review @" threadId="active" mention={mention} />,
    );
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(baseProps.submit).not.toHaveBeenCalled();
    const session = await screen.findByRole("option", { name: /Research/ });
    expect(screen.queryByText("Current conversation")).toBeNull();
    expect(get).toHaveBeenCalledWith("/api/mention/sessions?query=", expect.objectContaining({ requiresAuth: true }));
    fireEvent.click(session);
    const message = baseProps.setDraft.mock.lastCall?.[0];
    expect(message).toBe('Review @session:"other Research \\"report\\" 2026" ');
    unmount();
    render(<HumanMessageSection content={message} attachments={[]} />);
    expect(screen.getByText('Research "report" 2026')).toBeTruthy();
    expect(screen.queryByText(/other/)).toBeNull();
  });

  it("uses the active agent and session for MCP suggestions and preserves quoted names", async () => {
    const get = vi.spyOn(apiClient, "apiGet").mockResolvedValue(["Maps Server"]);
    const mention = { files: [], knowledgeBases: [], skills: [], agents: [], sessions: [] };
    render(<AgentMessageComposer {...baseProps} agentId="chat" threadId="t" draft="@map" mention={mention} />);
    fireEvent.click(await screen.findByRole("option", { name: /Maps Server/i }));
    expect(get).toHaveBeenCalledWith(
      "/api/mention/mcps?agent_id=chat&thread_id=t",
      expect.objectContaining({ requiresAuth: true }),
    );
    expect(baseProps.setDraft).toHaveBeenCalledWith('@mcp:"Maps Server" ');
  });

  it("debounces file search, aborts old requests and ignores late results even if fetch does not abort", async () => {
    vi.useFakeTimers();
    let resolveOld!: (items: unknown[]) => void;
    const oldFiles = new Promise<unknown[]>((resolve) => { resolveOld = resolve; });
    const get = vi.spyOn(apiClient, "apiGet")
      .mockReturnValueOnce(oldFiles)
      .mockResolvedValueOnce([{ path: "/workspace/Deep Reports", name: "Deep Reports", is_dir: true }]);
    const mention = { knowledgeBases: [], agents: [], sessions: [] };
    const props = { ...baseProps, mention, projectId: "pending" };
    const { rerender } = render(<AgentMessageComposer {...props} draft="@o" />);
    rerender(<AgentMessageComposer {...props} draft="@old" />);
    await act(() => vi.advanceTimersByTimeAsync(249));
    expect(get).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(1));
    expect(get.mock.calls[0][0]).toBe("/api/mention/search?query=old&project_id=pending");
    const signal = get.mock.calls[0][1].signal;
    rerender(<AgentMessageComposer {...props} draft="@deep" threadId="new" />);
    expect(signal?.aborted).toBe(true);
    await act(() => vi.advanceTimersByTimeAsync(250));
    expect(get.mock.calls[1][0]).toBe("/api/mention/search?query=deep&thread_id=new");
    await act(async () => resolveOld([{ path: "/old/deep", name: "deep", is_dir: false }]));
    expect(screen.getAllByRole("option")).toHaveLength(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Tab" });
    expect(baseProps.setDraft).toHaveBeenCalledWith('@file:"/workspace/Deep Reports/" ');
    expect(get.mock.calls[1][1].signal?.aborted).toBe(true);
  });

  it("deduplicates file paths and keeps the highlighted item when session results arrive", async () => {
    vi.useFakeTimers();
    vi.spyOn(apiClient, "apiGet").mockResolvedValue([{ thread_id: "s", title: "New result" }]);
    const mention = {
      files: [{ type: "file" as const, value: "report.md", label: "report.md" }],
      agents: [{ type: "agent" as const, value: "chat", label: "Chat" }],
      knowledgeBases: [],
    };
    const file = {
      file_id: "1", file_name: "report.md", content_type: "text/markdown", file_size: 3,
      bucket_name: "", object_name: "", access_url: "",
    };
    render(<AgentMessageComposer {...baseProps} attachments={[file]} draft="@" mention={mention} />);
    expect(screen.getAllByRole("option", { name: /report.md/ })).toHaveLength(1);
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "ArrowDown" });
    await act(() => vi.advanceTimersByTimeAsync(250));
    expect(screen.getByRole("option", { name: "Chat" }).getAttribute("aria-selected")).toBe("true");
    fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
    expect(baseProps.setDraft).toHaveBeenCalledWith("@agent:chat ");
  });

  it("keeps matching local items available if a remote search fails", async () => {
    vi.spyOn(apiClient, "apiGet").mockRejectedValue(new Error("offline"));
    const mention = {
      skills: [{ type: "skill" as const, value: "audit", label: "Audit" }],
      sessions: [], knowledgeBases: [], agents: [],
    };
    render(<AgentMessageComposer {...baseProps} draft="@audit" mention={mention} />);
    expect(await screen.findByText("Search failed")).toBeTruthy();
    fireEvent.click(screen.getByRole("option", { name: "Audit" }));
    expect(baseProps.setDraft).toHaveBeenCalledWith("@skill:audit ");
  });

  it("deletes an entire @mention token atomically on Backspace", () => {
    const setDraft = vi.fn();
    const draft = "Read @file:/workspace/report.md";
    render(
      <AgentMessageComposer
        {...baseProps}
        draft={draft}
        setDraft={setDraft}
      />,
    );

    const editor = screen.getByRole("textbox", {
      name: "Message",
    }) as HTMLTextAreaElement;
    editor.setSelectionRange(draft.length, draft.length);

    fireEvent.keyDown(editor, { key: "Backspace" });
    expect(setDraft).toHaveBeenCalledWith("Read ");
  });
});

it("submits queue or steer while preserving the explicit stop action", () => {
  const submit = vi.fn();
  const cancel = vi.fn();
  render(<AgentMessageComposer {...baseProps} draft="next" running submit={submit} cancel={cancel} />);
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Message" }), { key: "Enter" });
  expect(submit).toHaveBeenLastCalledWith("enqueue");
  fireEvent.click(screen.getByRole("button", { name: "Dispatch policy" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Steer response" }));
  const sendButton = screen.getByRole("button", { name: "Send message" });
  expect(sendButton.className).toContain("rounded-full");
  fireEvent.click(sendButton);
  expect(submit).toHaveBeenLastCalledWith("steer");
  fireEvent.click(screen.getByRole("button", { name: "Cancel response" }));
  expect(cancel).toHaveBeenCalledOnce();
});

it("disables Steer response and falls back to enqueue when canSteer is false", () => {
  const submit = vi.fn();
  const { rerender } = render(
    <AgentMessageComposer {...baseProps} draft="next" running canSteer={true} submit={submit} />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Dispatch policy" }));
  fireEvent.click(screen.getByRole("menuitem", { name: "Steer response" }));

  rerender(
    <AgentMessageComposer {...baseProps} draft="next" running canSteer={false} submit={submit} />,
  );
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  expect(submit).toHaveBeenLastCalledWith("enqueue");

  fireEvent.click(screen.getByRole("button", { name: "Dispatch policy" }));
  expect(
    screen.getByRole("menuitem", { name: "Steer response" }).getAttribute("aria-disabled"),
  ).toBe("true");
});
