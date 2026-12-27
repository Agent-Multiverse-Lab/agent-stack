import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type {
  ChangeEvent,
  ClipboardEvent,
  DragEvent,
  KeyboardEvent,
  ReactNode,
  SubmitEvent,
} from "react";
import {
  ArrowUpIcon,
  BookOpenIcon,
  FileTextIcon,
  FolderIcon,
  ListEndIcon,
  CornerDownRightIcon,
  LoaderCircleIcon,
  MessageSquareIcon,
  MicIcon,
  PaperclipIcon,
  PlugIcon,
  PlusIcon,
  SquareIcon,
  WandSparklesIcon,
} from "lucide-react";
import { createShader, playSweep, accentChain, ACCENTS } from "glimm";

const RAINBOW = accentChain([
  ACCENTS.red,
  ACCENTS.orange,
  ACCENTS.yellow,
  ACCENTS.green,
  ACCENTS.cyan,
  ACCENTS.blue,
  ACCENTS.purple,
]);

import type { UploadedAttachmentResponse } from "@/api/attachment";
import { useMentionSources } from "@/pages/chat/hooks/useMentionSources";
import { AgentAvatar } from "@/components/common/AgentAvatar";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuGroup,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useReceiveChatEntry } from "@/context/ChatEntry";
import { useTranslation } from "@/i18n";
import { Attachment } from "@/pages/chat/components/Attachment";
import { ChatAgentPicker } from "./ChatAgentPicker";
import { ToolApprovalModeSelector } from "./ToolApprovalModeSelector";
import type { ToolApprovalMode } from "@/api/agent-run";
import { ModelSelector } from "@/components/common/ModelSelector";
import {
  expandMentionDeletionRange,
  findActiveMentionQuery,
  formatMentionItem,
  parseMentionText,
  replaceRawRange,
  splitTextByQuery,
  type MentionItem,
  type MentionSources,
} from "@/pages/chat/mentions";
import type { Agent } from "@/types/agent";
import type { ChatModelOption } from "@/types/model";

type AgentMessageComposerProps = {
  draft: string;
  messageLabel?: string;
  contextUsage?: ReactNode;
  setDraft: (value: string) => void;
  attachments: UploadedAttachmentResponse[];
  uploading: number;
  running: boolean;
  canSteer?: boolean;
  sendDisabled?: boolean;
  disabled: boolean;
  modelId: string;
  models: ChatModelOption[];
  modelsLoading: boolean;
  placement: "top" | "bottom";
  threadId?: string;
  projectId?: string;
  agentId?: string;
  agents?: Agent[];
  selectAgent?: (id: string) => void;
  mention?: MentionSources;
  selectModel: (id: string) => void;
  toolApprovalMode?: ToolApprovalMode;
  selectToolApproval?: (mode: ToolApprovalMode) => void;
  upload: (files: File[]) => void;
  removeAttachment: (id: string) => void;
  submit: (policy?: "enqueue" | "steer") => void;
  cancel: () => void;
};

type SpeechRecognitionResultLike = {
  0: { transcript: string };
  length: number;
};

type SpeechRecognitionEventLike = {
  results: ArrayLike<SpeechRecognitionResultLike>;
};

type SpeechRecognitionLike = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechRecognitionEventLike) => void) | null;
  onend: (() => void) | null;
  onerror: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type SpeechRecognitionConstructor = new () => SpeechRecognitionLike;
type SpeechRecognitionWindow = Window & {
  SpeechRecognition?: SpeechRecognitionConstructor;
  webkitSpeechRecognition?: SpeechRecognitionConstructor;
};

const COMPOSER_MIN_HEIGHT = 44;
const COMPOSER_MAX_HEIGHT = 200;
const CONTROL_MOTION_DURATION = 240;

function HighlightedText({
  text,
  query,
}: {
  text: string;
  query: string;
}) {
  const parts = splitTextByQuery(text, query);
  return (
    <>
      {parts.map((part, index) => (
        <span
          key={`${part.text}-${index}`}
          className={part.isMatch ? "font-semibold text-primary" : undefined}
        >
          {part.text}
        </span>
      ))}
    </>
  );
}

function MentionItemIcon({ item }: { item: MentionItem }) {
  if (item.type === "file") {
    return item.isDir ? (
      <FolderIcon className="size-4 shrink-0 text-muted-foreground" />
    ) : (
      <FileTextIcon className="size-4 shrink-0 text-muted-foreground" />
    );
  }
  if (item.type === "session") {
    return <MessageSquareIcon className="size-4 shrink-0 text-primary" />;
  }
  if (item.type === "knowledge") {
    return <BookOpenIcon className="size-4 shrink-0 text-primary" />;
  }
  if (item.type === "agent") {
    return <AgentAvatar seed={item.value} className="size-4 rounded-[4px]" />;
  }
  if (item.type === "skill") {
    return <WandSparklesIcon className="size-4 shrink-0 text-primary" />;
  }
  return <PlugIcon className="size-4 shrink-0 text-muted-foreground" />;
}

function MentionItemContent({ item, query }: { item: MentionItem; query: string }) {
  return (
    <>
      <MentionItemIcon item={item} />
      <span className="max-w-1/2 truncate font-medium">
        <HighlightedText text={item.label} query={query} />
      </span>
      {item.description && (
        <span className="min-w-0 flex-1 truncate text-xs text-muted-foreground">
          <HighlightedText text={item.description} query={query} />
        </span>
      )}
    </>
  );
}

export function AgentMessageComposer({
  draft,
  messageLabel,
  contextUsage,
  setDraft,
  attachments,
  uploading,
  running,
  canSteer = true,
  sendDisabled = false,
  disabled,
  modelId,
  models,
  modelsLoading,
  placement,
  threadId,
  projectId,
  agentId,
  agents,
  selectAgent,
  mention,
  selectModel,
  toolApprovalMode,
  selectToolApproval,
  upload,
  removeAttachment,
  submit,
  cancel,
}: AgentMessageComposerProps) {
  const { t, i18n } = useTranslation();
  useReceiveChatEntry(!threadId && agents !== undefined, draft, setDraft, selectAgent);
  const composer = useRef<HTMLFormElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  const editor = useRef<HTMLTextAreaElement>(null);
  const controls = useRef<HTMLDivElement>(null);
  const mentionPopupRef = useRef<HTMLDivElement>(null);
  const previousPositions = useRef(new Map<string, DOMRect>());
  const recognition = useRef<SpeechRecognitionLike | null>(null);
  const dictationBase = useRef("");
  const setDraftRef = useRef(setDraft);
  const [dispatchPolicy, setDispatchPolicy] = useState<"enqueue" | "steer">("enqueue");
  const [composing, setComposing] = useState(false);
  const [draggingFiles, setDraggingFiles] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [speechSupported, setSpeechSupported] = useState<boolean | null>(null);
  const [listening, setListening] = useState(false);
  const [modelSweep, setModelSweep] = useState(0);
  const [actionsOpen, setActionsOpen] = useState(false);
  const [actionQuery, setActionQuery] = useState("");
  const [caretOffset, setCaretOffset] = useState<number | null>(null);
  const [dismissedMentionStart, setDismissedMentionStart] = useState<
    number | null
  >(null);
  const [selectedMention, setSelectedMention] = useState<string | null>(null);
  const glimmRef = useRef<HTMLCanvasElement>(null);
  const shaderRef = useRef<ReturnType<typeof createShader> | null>(null);
  const sweepingRef = useRef(false);

  const makeShader = () => {
    const canvas = glimmRef.current;
    if (!canvas) return null;
    const random = Math.random;
    Math.random = () => 0;
    try {
      return createShader({
        canvas,
        palette: RAINBOW,
        direction: "ltr",
        bandTight: 10,
        swellAmount: 0.85,
      });
    } finally {
      Math.random = random;
    }
  };

  useEffect(() => {
    shaderRef.current = makeShader();
    return () => {
      shaderRef.current?.destroy();
      shaderRef.current = null;
    };
  }, []);

  const celebrate = () => {
    if (sweepingRef.current) return;
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) return;
    shaderRef.current?.destroy();
    const shader = makeShader();
    shaderRef.current = shader;
    if (!shader) return;
    sweepingRef.current = true;
    const sweep = playSweep(shader, {
      palette: RAINBOW,
      direction: "ltr",
      sweepMs: 570,
      outroMs: 80,
      peakAlpha: 1.3,
      bandTight: 10,
      brightness: 1.4,
      swellAmount: 1,
      waveSpeed: 1.8,
      easing: "easeOutExpo",
    });
    sweep.done.finally(() => {
      sweepingRef.current = false;
    });
  };

  setDraftRef.current = setDraft;

  const hasContent = Boolean(draft.trim() || attachments.length);
  const sendBlocked = disabled || sendDisabled || uploading > 0 || !hasContent;
  const showDispatch = running && hasContent;

  useEffect(() => {
    const speechWindow = window as SpeechRecognitionWindow;
    const Recognition =
      speechWindow.SpeechRecognition || speechWindow.webkitSpeechRecognition;
    if (!Recognition) {
      setSpeechSupported(false);
      return;
    }

    const instance = new Recognition();
    instance.continuous = false;
    instance.interimResults = true;
    instance.lang = document.documentElement.lang || navigator.language;
    instance.onresult = (event) => {
      let transcript = "";
      for (let index = 0; index < event.results.length; index += 1) {
        transcript += event.results[index]?.[0]?.transcript || "";
      }
      const base = dictationBase.current.trimEnd();
      const spoken = transcript.trim();
      setDraftRef.current(`${base}${base && spoken ? " " : ""}${spoken}`);
    };
    instance.onend = () => setListening(false);
    instance.onerror = () => setListening(false);
    recognition.current = instance;
    setSpeechSupported(true);

    return () => {
      instance.abort();
      recognition.current = null;
    };
  }, []);

  useEffect(() => {
    if (recognition.current) {
      recognition.current.lang =
        i18n.language || document.documentElement.lang || navigator.language;
    }
  }, [i18n.language]);

  useEffect(() => {
    if ((disabled || running) && listening) {
      recognition.current?.stop();
      setListening(false);
    }
  }, [disabled, listening, running]);

  const resolvedCaret =
    caretOffset === null
      ? draft.length
      : Math.max(0, Math.min(caretOffset, draft.length));
  const activeMention =
    disabled || composing ? null : findActiveMentionQuery(draft, resolvedCaret);
  const mentionOpen =
    !actionsOpen && Boolean(activeMention) && dismissedMentionStart !== activeMention?.start;

  const mentionQuery = actionsOpen ? actionQuery : activeMention?.query ?? "";
  const candidates = useMentionSources(actionsOpen || mentionOpen ? mentionQuery : null, agentId, threadId, mention, projectId);

  useEffect(() => {
    setSelectedMention(null);
  }, [mentionQuery, mentionOpen, threadId, projectId, agentId]);

  useEffect(() => {
    if (!mentionOpen || !activeMention) return;

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (editor.current?.contains(target)) return;
      if (mentionPopupRef.current?.contains(target)) return;
      setDismissedMentionStart(activeMention.start);
    };

    document.addEventListener("pointerdown", handlePointerDown);
    return () => document.removeEventListener("pointerdown", handlePointerDown);
  }, [activeMention, mentionOpen]);


  useLayoutEffect(() => {
    const textarea = editor.current;
    if (!textarea) return;

    // Measure without a height transition so shrinking never reads the old height.
    textarea.style.height = "0px";
    const contentHeight = draft ? textarea.scrollHeight : COMPOSER_MIN_HEIGHT;
    const nextHeight = Math.min(
      COMPOSER_MAX_HEIGHT,
      Math.max(COMPOSER_MIN_HEIGHT, contentHeight),
    );
    textarea.style.height = `${nextHeight}px`;
    textarea.style.overflowY =
      contentHeight > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";

    const nextExpanded =
      draft.includes("\n") || contentHeight > COMPOSER_MIN_HEIGHT + 8;
    setExpanded((current) =>
      current === nextExpanded ? current : nextExpanded,
    );
  }, [draft]);

  useLayoutEffect(() => {
    const container = controls.current;
    if (!container) return;

    const reduceMotion =
      window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const nextPositions = new Map<string, DOMRect>();

    container
      .querySelectorAll<HTMLElement>("[data-composer-control]")
      .forEach((element) => {
        const key = element.dataset.composerControl;
        if (!key) return;

        const next = element.getBoundingClientRect();
        const previous = previousPositions.current.get(key);
        nextPositions.set(key, next);

        if (!previous || reduceMotion || typeof element.animate !== "function") {
          return;
        }

        const deltaX = previous.left - next.left;
        const deltaY = previous.top - next.top;
        if (deltaX === 0 && deltaY === 0) return;

        element.animate(
          [
            { transform: `translate(${deltaX}px, ${deltaY}px)` },
            { transform: "translate(0, 0)" },
          ],
          {
            duration: CONTROL_MOTION_DURATION,
            easing: "cubic-bezier(0.22, 1, 0.36, 1)",
          },
        );
      });

    previousPositions.current = nextPositions;
  }, [expanded]);

  const normalizedQuery = mentionQuery.trim().toLowerCase();

  const matchesQuery = (item: MentionItem) => {
    if (!normalizedQuery) return true;
    return [item.type, item.label, item.value, item.description]
      .filter(Boolean)
      .some((text) => String(text).toLowerCase().includes(normalizedQuery));
  };

  const mergedFileCandidates = (() => {
    const seen = new Set<string>();
    const list: MentionItem[] = [];
    const push = (item: MentionItem) => {
      if (!item.value || seen.has(item.value)) return;
      seen.add(item.value);
      list.push(item);
    };
    attachments.forEach((attachment) => {
      push({
        type: "file",
        value: attachment.file_name,
        label: attachment.file_name,
        description: attachment.content_type,
      });
    });
    candidates.files.forEach(push);
    return list.filter(matchesQuery);
  })();

  const groups = [
    { label: t("Files"), items: mergedFileCandidates },
    { label: t("Sessions"), items: candidates.sessions.filter(matchesQuery) },
    { label: t("Knowledge"), items: candidates.knowledgeBases.filter(matchesQuery) },
    { label: t("Agents"), items: candidates.agents.filter(matchesQuery) },
    { label: t("Skills"), items: candidates.skills.filter(matchesQuery) },
    { label: t("MCP"), items: candidates.mcps.filter(matchesQuery) },
  ];
  const flatMentionItems = groups.flatMap(({ items }) => items);
  // 异步结果可能插入当前选项之前，键盘选择按资源身份保持。
  const itemKey = (item: MentionItem) => `${item.type}:${item.value}`;
  const selectedIndex = Math.max(0, flatMentionItems.findIndex((item) => itemKey(item) === selectedMention));
  const selectedItem = flatMentionItems[selectedIndex];
  const resourceStatus = (candidates.pending || candidates.failed || !selectedItem) && (
    <div role="status" className="px-3 py-2 text-center text-[13px] text-muted-foreground">
      {candidates.pending ? t("Loading") : candidates.failed ? t("Search failed") : t("No matching items to mention")}
    </div>
  );

  useLayoutEffect(() => {
    if (selectedMention) {
      mentionPopupRef.current?.querySelector('[aria-selected="true"]')
        ?.scrollIntoView?.({ block: "nearest" });
    }
  }, [selectedMention, selectedIndex]);

  const selectMentionItem = (item: MentionItem) => {
    if (disabled) return;
    const textarea = editor.current;
    if (!textarea) return;
    const selection = { start: textarea.selectionStart, end: textarea.selectionEnd };
    // 添加菜单尊重当前选区，光标落在引用内部时从整条引用之后插入。
    let range = activeMention ?? selection;
    if (actionsOpen) {
      range = selection.start !== selection.end
        ? expandMentionDeletionRange(draft, selection.start, selection.end) ?? selection
        : findActiveMentionQuery(draft, selection.start) ?? selection;
    }
    const previous = parseMentionText(draft).find((segment) =>
      segment.kind === "mention" && segment.start < range.start && segment.end >= range.start);
    if (previous) range = { start: previous.end, end: Math.max(previous.end, range.end) };
    const tokenText = `${previous ? " " : ""}${formatMentionItem(item)} `;
    const nextDraft = replaceRawRange(draft, range.start, range.end, tokenText);
    const nextCaret = range.start + tokenText.length;
    setDismissedMentionStart(range.start);
    setCaretOffset(nextCaret);
    setDraft(nextDraft);
    requestAnimationFrame(() => {
      const textarea = editor.current;
      if (!textarea) return;
      textarea.focus();
      textarea.setSelectionRange(nextCaret, nextCaret);
    });
  };

  const selectFiles = (files: FileList | null) => {
    if (files?.length) upload(Array.from(files));
  };

  const onDragFiles = (event: DragEvent) => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = disabled ? "none" : "copy";
    setDraggingFiles(!disabled);
  };

  const onDrop = (event: DragEvent) => {
    setDraggingFiles(false);
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    event.stopPropagation();
    if (!disabled) selectFiles(event.dataTransfer.files);
  };

  const onPaste = (event: ClipboardEvent) => {
    if (!disabled && event.clipboardData.files.length) {
      event.preventDefault();
      selectFiles(event.clipboardData.files);
    }
  };

  const stopDictation = () => {
    if (!listening) return;
    recognition.current?.stop();
    setListening(false);
  };

  const effectiveDispatchPolicy: "enqueue" | "steer" =
    dispatchPolicy === "steer" && !canSteer ? "enqueue" : dispatchPolicy;

  const submitMessage = () => {
    stopDictation();
    setDismissedMentionStart(null);
    setCaretOffset(null);
    submit(running ? effectiveDispatchPolicy : undefined);
  };

  const toggleDictation = () => {
    const instance = recognition.current;
    if (!instance) return;
    if (listening) {
      stopDictation();
      return;
    }

    dictationBase.current = draft;
    try {
      instance.start();
      setListening(true);
    } catch {
      setListening(false);
    }
  };

  const onDraftChange = (event: ChangeEvent<HTMLTextAreaElement>) => {
    const nextValue = event.target.value;
    const caret = event.target.selectionStart ?? nextValue.length;
    setDismissedMentionStart(null);
    setCaretOffset(caret);
    setDraft(nextValue);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Safari can dispatch compositionend before the Enter confirming an IME candidate.
    if (composing || event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
    if (mentionOpen && activeMention) {
      if (event.key === "Escape") {
        event.preventDefault();
        setDismissedMentionStart(activeMention.start);
        return;
      }
      if (event.key === "Enter" && !event.shiftKey && !selectedItem && candidates.pending) {
        event.preventDefault();
        return;
      }
      if (selectedItem) {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
          event.preventDefault();
          const count = flatMentionItems.length;
          const offset = event.key === "ArrowDown" ? 1 : -1;
          setSelectedMention(itemKey(flatMentionItems[(selectedIndex + offset + count) % count]));
          return;
        }
        if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
          event.preventDefault();
          selectMentionItem(selectedItem);
          return;
        }
      }
    }

    if (event.key === "Backspace" || event.key === "Delete") {
      const textarea = event.currentTarget;
      const start = textarea.selectionStart ?? draft.length;
      const end = textarea.selectionEnd ?? start;
      const direction =
        event.key === "Backspace" && start === end ? "backward" : "forward";
      const expandedRange = expandMentionDeletionRange(
        draft,
        start,
        end,
        direction,
      );
      if (expandedRange) {
        event.preventDefault();
        const nextDraft = replaceRawRange(
          draft,
          expandedRange.start,
          expandedRange.end,
          "",
        );
        setDismissedMentionStart(null);
        setCaretOffset(expandedRange.start);
        setDraft(nextDraft);
        requestAnimationFrame(() => {
          textarea.focus();
          textarea.setSelectionRange(expandedRange.start, expandedRange.start);
        });
        return;
      }
    }

    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      if (!sendBlocked) submitMessage();
    }
  };

  const onSubmit = (event: SubmitEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!sendBlocked) submitMessage();
  };

  const onSelectModel = (id: string) => {
    if (id !== modelId) {
      setModelSweep((current) => current + 1);
      celebrate();
    }
    selectModel(id);
  };

  const dictationLabel = speechSupported
    ? listening
      ? t("Stop dictation")
      : t("Start dictation")
    : t("Dictation is not supported in this browser");

  return (
    <form
      ref={composer}
      aria-label={t("Agent message composer")}
      aria-busy={uploading > 0}
      data-expanded={expanded}
      className="@container relative isolate flex w-full min-w-0 flex-col rounded-[1.4rem] border border-border bg-card px-3 pt-[0.8rem] pb-[0.6rem] shadow-sm transition-shadow duration-200 focus-within:border-ring/30 focus-within:ring-2 focus-within:ring-ring/10 motion-reduce:transition-none max-[520px]:rounded-[15px] max-[520px]:px-3.5 max-[520px]:py-2.5"
      onSubmit={onSubmit}
      onClick={(event) => {
        const target = event.target;
        if (!(target instanceof Element) || !event.currentTarget.contains(target)) return;
        if (!target.closest("button,a,input,textarea,select,[role=menuitem],[role=option]")) {
          editor.current?.focus();
        }
      }}
      onDragEnter={onDragFiles}
      onDragOver={onDragFiles}
      onDragLeave={(event) => {
        if (event.relatedTarget instanceof Node && event.currentTarget.contains(event.relatedTarget)) return;
        setDraggingFiles(false);
      }}
      onDrop={onDrop}
      onPaste={onPaste}
    >
      <canvas
        ref={glimmRef}
        aria-hidden="true"
        data-model-sweep={modelSweep > 0 ? "" : undefined}
        className="pointer-events-none absolute inset-0 -z-10 h-full w-full"
        style={{ borderRadius: "inherit" }}
      />

      {draggingFiles && !disabled && (
        <div role="status" className="pointer-events-none absolute inset-1.5 z-50 grid place-items-center rounded-xl border border-dashed border-primary bg-card/95 text-[13px] font-medium text-primary">
          {t("Drop to upload attachments")}
        </div>
      )}
      {mentionOpen && activeMention && !disabled && !draggingFiles && (
        <div
          ref={mentionPopupRef}
          role="listbox"
          aria-label={t("Mention suggestions")}
          aria-busy={candidates.pending}
          onMouseDown={(event) => event.preventDefault()}
          className={` absolute inset-x-0 z-50 max-h-[280px] overflow-y-auto rounded-xl border border-border bg-popover py-2 text-popover-foreground shadow-lg ${
            placement === "top" ? "bottom-full mb-2" : "top-full mt-2"
          }`}
        >
          {groups.map(({ label, items }) => items.length > 0 && (
            <div key={label} className="mb-1 last:mb-0">
              <div className="mb-0.5 border-b border-border/60 px-2.5 py-1 text-xs text-muted-foreground">
                {label}
              </div>
              {items.map((item) => {
                const selected = item === selectedItem;
                return (
                  <Button
                    key={itemKey(item)}
                    type="button"
                    variant="ghost"
                    role="option"
                    aria-label={item.label}
                    aria-selected={selected}
                    onMouseEnter={() => setSelectedMention(itemKey(item))}
                    onClick={() => selectMentionItem(item)}
                    className={`mx-1 flex h-auto w-[calc(100%-0.5rem)] items-center justify-start gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] font-normal ${
                      selected
                        ? "bg-selection text-selection-foreground hover:bg-selection hover:text-selection-foreground"
                        : "text-foreground"
                    }`}
                  >
                    <MentionItemContent item={item} query={mentionQuery} />
                  </Button>
                );
              })}
            </div>
          ))}

          {resourceStatus}
        </div>
      )}

      {(attachments.length > 0 || uploading > 0) && (
        <ul className="relative z-10 m-0 flex w-full list-none flex-wrap gap-2 p-0 pb-2 [&>li]:max-w-full">
          {attachments.map((item) => (
            <Attachment
              key={item.file_id}
              attachment={item}
              remove={removeAttachment}
            />
          ))}
          {uploading > 0 && (
            <li
              className="flex h-9 items-center gap-2 rounded-md bg-muted px-3 text-xs text-muted-foreground motion-safe:animate-in motion-safe:fade-in motion-safe:zoom-in-95 motion-safe:duration-200"
              role="status"
            >
              <LoaderCircleIcon className="size-3.5 animate-spin motion-reduce:animate-none" />
              {uploading > 1
                ? t("Uploading {{files}} files…", { files: uploading })
                : t("Uploading…")}
            </li>
          )}
        </ul>
      )}

      <div
        ref={controls}
        className="relative z-10 flex w-full flex-col gap-2"
      >
        <Input
          ref={fileInput}
          className="hidden"
          type="file"
          multiple
          tabIndex={-1}
          onChange={(event) => {
            selectFiles(event.target.files);
            event.target.value = "";
          }}
        />

        <Textarea
          ref={editor}
          value={draft}
          onChange={onDraftChange}
          onClick={(event) => {
            const caret =
              event.currentTarget.selectionStart ??
              event.currentTarget.value.length;
            setDismissedMentionStart(null);
            setCaretOffset(caret);
          }}
          onKeyDown={onKeyDown}
          onCompositionStart={() => setComposing(true)}
          onCompositionEnd={(event) => {
            setComposing(false);
            const caret =
              event.currentTarget.selectionStart ??
              event.currentTarget.value.length;
            setDismissedMentionStart(null);
            setCaretOffset(caret);
          }}
          disabled={disabled}
          aria-label={messageLabel ?? t("Message")}
          placeholder={listening ? t("Listening…") : t("Ask anything. Use @ to reference chats, files, skills or agents.")}
          rows={1}
          className="field-sizing-fixed max-h-[200px] min-h-11 @max-[28rem]:min-h-[54px] @max-[19rem]:min-h-[76px] min-w-0 resize-none rounded-none border-0 bg-transparent p-0 text-[15px] leading-[1.5] shadow-none focus-visible:ring-0 disabled:bg-transparent disabled:opacity-60 placeholder:text-muted-foreground"
        />

        <div className="flex items-center justify-between gap-2 @max-[19rem]:flex-wrap">
          <div className="flex min-w-0 shrink-0 items-center gap-0.5">
            <DropdownMenu onOpenChange={(open) => {
              setActionsOpen(open);
              if (!open) setActionQuery("");
            }}>
              <DropdownMenuTrigger
                render={<Button variant="ghost" size="icon" />}
                type="button"
                disabled={disabled}
                aria-label={t("Action menu")}
                data-composer-control="actions"
                className="size-[30px] rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <PlusIcon className="transition-transform duration-200 group-aria-expanded/button:rotate-45 motion-reduce:transition-none" />
              </DropdownMenuTrigger>
              <DropdownMenuContent
                anchor={composer}
                side={placement}
                align="start"
                aria-label={t("Actions menu")}
                className="max-h-[min(22rem,var(--available-height))] p-2"
              >
                <Input
                  type="search"
                  aria-label={t("Search resources")}
                  placeholder={t("Search resources")}
                  value={actionQuery}
                  onChange={(event) => setActionQuery(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key !== "Escape" && event.key !== "ArrowDown" && event.key !== "ArrowUp") {
                      event.stopPropagation();
                    }
                  }}
                  className="sticky -top-2 z-10 mb-1 h-9 border-0 bg-popover px-2 shadow-none focus-visible:ring-0"
                />
                <DropdownMenuItem
                  className="gap-2 rounded-md px-2 py-1.5"
                  onClick={() => fileInput.current?.click()}
                >
                  <PaperclipIcon aria-hidden="true" />
                  <span className="flex min-w-0 flex-col gap-0.5">
                    <span>{t("Add attachment")}</span>
                    <span className="text-xs text-muted-foreground">
                      {t("Upload files from your device")}
                    </span>
                  </span>
                </DropdownMenuItem>
                {groups.map(({ label, items }) => items.length > 0 && (
                  <DropdownMenuGroup key={label}>
                    <DropdownMenuLabel className="mt-1 border-t">{label}</DropdownMenuLabel>
                    {items.map((item) => (
                      <DropdownMenuItem
                        key={itemKey(item)}
                        aria-label={item.label}
                        onClick={() => selectMentionItem(item)}
                        className="gap-2 text-[13px]"
                      >
                        <MentionItemContent item={item} query={mentionQuery} />
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuGroup>
                ))}
                {resourceStatus}
              </DropdownMenuContent>
            </DropdownMenu>
            {agents?.length && selectAgent ? (
              <ChatAgentPicker
                agents={agents}
                agentId={agentId}
                selectAgent={selectAgent}
                disabled={disabled || running}
              />
            ) : threadId && agentId ? (
              <span className="flex h-[30px] max-w-36 items-center gap-1.5 px-1.5 text-[13px] text-muted-foreground" title={agentId}>
                <AgentAvatar seed={agentId} className="size-5 rounded-md" />
                <span className="truncate @max-[30rem]:sr-only">{agentId}</span>
              </span>
            ) : null}
            {toolApprovalMode && selectToolApproval && (
              <ToolApprovalModeSelector mode={toolApprovalMode} select={selectToolApproval}
                placement={placement} disabled={disabled} />
            )}
          </div>

          <div className="ml-auto flex min-w-0 items-center justify-end gap-0.5 @max-[19rem]:flex-wrap">
            {showDispatch && (
              <DropdownMenu>
                <DropdownMenuTrigger
                  render={<Button variant="ghost" size="sm" />}
                  type="button"
                  className="h-7 gap-1 rounded-md px-1.5 text-muted-foreground"
                  disabled={disabled}
                  aria-label={t("Dispatch policy")}
                  title={t(effectiveDispatchPolicy === "enqueue" ? "Queue message" : "Steer response")}
                >
                  {effectiveDispatchPolicy === "enqueue"
                    ? <ListEndIcon aria-hidden className="hidden @max-[27rem]:block" />
                    : <CornerDownRightIcon aria-hidden className="hidden @max-[27rem]:block" />}
                  <span className="@max-[27rem]:sr-only">
                    {t(effectiveDispatchPolicy === "enqueue" ? "Queue message" : "Steer response")}
                  </span>
                </DropdownMenuTrigger>
                <DropdownMenuContent side={placement}>
                  <DropdownMenuItem onClick={() => setDispatchPolicy("enqueue")}>{t("Queue message")}</DropdownMenuItem>
                  <DropdownMenuItem disabled={!canSteer} onClick={() => setDispatchPolicy("steer")}>{t("Steer response")}</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            {contextUsage}
            <div
              data-composer-control="model"
              className="min-w-[30px] max-w-[168px] [&>button]:max-w-full"
            >
              <ModelSelector
                models={models}
                selectedId={modelId}
                loading={modelsLoading}
                disabled={disabled || running}
                placement={placement}
                select={onSelectModel}
              />
            </div>

            <Tooltip>
              <TooltipTrigger
                render={<Button variant="ghost" size="icon" />}
                type="button"
                disabled={disabled || running || speechSupported !== true}
                aria-label={dictationLabel}
                aria-pressed={listening}
                data-composer-control="dictation"
                onClick={toggleDictation}
                className="mr-1.5 size-[30px] rounded-lg text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                {listening ? (
                  <span className="flex h-4 items-center gap-0.5" aria-hidden="true">
                    <span className="agent-composer-wave-bar" />
                    <span className="agent-composer-wave-bar" />
                    <span className="agent-composer-wave-bar" />
                  </span>
                ) : (
                  <MicIcon />
                )}
              </TooltipTrigger>
              <TooltipContent>{dictationLabel}</TooltipContent>
            </Tooltip>

            {showDispatch && (
              <Tooltip>
                <TooltipTrigger
                  render={<Button variant="default" size="icon" />}
                  type="button"
                  disabled={sendBlocked}
                  aria-label={t("Send message")}
                  onClick={submitMessage}
                  className="mr-1 size-8 rounded-full shadow-sm disabled:shadow-none"
                >
                  <ArrowUpIcon />
                </TooltipTrigger>
                <TooltipContent>{t("Send")}</TooltipContent>
              </Tooltip>
            )}
            <Tooltip>
              <TooltipTrigger
                render={<Button variant="default" size="icon" />}
                type="button"
                disabled={running ? disabled : sendBlocked}
                aria-label={running ? t("Cancel response") : t("Send message")}
                data-composer-control="submit"
                onClick={running ? cancel : submitMessage}
                className="size-8 rounded-full shadow-sm disabled:shadow-none"
              >
                {running ? (
                  <SquareIcon className="size-3.5" fill="currentColor" />
                ) : (
                  <ArrowUpIcon />
                )}
              </TooltipTrigger>
              <TooltipContent>{running ? t("Cancel") : t("Send")}</TooltipContent>
            </Tooltip>
          </div>
        </div>
      </div>
    </form>
  );
}
