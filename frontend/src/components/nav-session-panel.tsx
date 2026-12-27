import { useEffect, useId, useRef, useState, type ReactNode } from "react"
import { createPortal } from "react-dom"
import { HistoryIcon, MessageCirclePlusIcon, PanelLeftIcon, SearchIcon } from "lucide-react"
import { Link, useLocation } from "react-router"
import { cn } from "cn"

import { Button } from "@/components/ui/button"
import { useTranslation } from "@/i18n"

export function NavSessionPanel({ rail, newChatUrl, onSearch, children }: {
  rail: HTMLDivElement | null
  newChatUrl: string | null
  onSearch: () => void
  children: ReactNode
}) {
  const { t } = useTranslation()
  const { key } = useLocation()
  const panelId = useId()
  const panel = useRef<HTMLElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const search = useRef<HTMLButtonElement>(null)
  const timer = useRef<number>(undefined)
  const [pinned, setPinned] = useState(false)
  const [peek, setPeek] = useState(false)
  const visible = pinned || peek

  useEffect(() => {
    setPeek(false)
    return () => window.clearTimeout(timer.current)
  }, [key])

  function close() {
    setPinned(false)
    setPeek(false)
    trigger.current?.focus()
  }

  function enter() {
    window.clearTimeout(timer.current)
    setPeek(true)
  }

  function leave() {
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(() => {
      if (panel.current?.matches(":hover, :focus-within") || trigger.current?.matches(":hover")) return
      if (!document.querySelector('[role="menu"], [role="dialog"]')) setPeek(false)
    }, 200)
  }

  useEffect(() => {
    if (pinned || !peek) return
    function dismiss(event: PointerEvent) {
      if (!(event.target instanceof Element)) return
      if (trigger.current?.contains(event.target) || panel.current?.contains(event.target)) return
      if (!event.target.closest('[role="menu"], [role="dialog"]')) setPeek(false)
    }
    function escape(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented || event.isComposing) return
      if (!document.querySelector('[role="menu"], [role="dialog"]')) close()
    }
    document.addEventListener("pointerdown", dismiss)
    window.addEventListener("keydown", escape)
    return () => {
      document.removeEventListener("pointerdown", dismiss)
      window.removeEventListener("keydown", escape)
    }
  }, [pinned, peek])

  function focusPanel() {
    enter()
    window.requestAnimationFrame(() => search.current?.focus())
  }

  // Keep the list outside the collapsed sidebar so its icon-only styles don't apply.
  return <>
    {rail && createPortal(
      <Button
        ref={trigger}
        variant="ghost"
        size="icon"
        aria-label={t("Session history")}
        aria-controls={panelId}
        aria-expanded={visible}
        className="mx-auto flex text-sidebar-foreground"
        onPointerEnter={(event) => { if (event.pointerType === "mouse") enter() }}
        onPointerLeave={leave}
        onClick={focusPanel}
        onKeyDown={(event) => {
          if (event.key !== "ArrowDown") return
          event.preventDefault()
          focusPanel()
        }}
      >
        <HistoryIcon />
      </Button>,
      rail,
    )}
    <aside
      ref={panel}
      id={panelId}
      aria-label={t("Sessions")}
      hidden={!visible}
      onPointerEnter={enter}
      onPointerLeave={leave}
      onBlur={leave}
      className={cn(
        "z-30 flex min-h-0 w-[250px] shrink-0 flex-col bg-card text-sidebar-foreground",
        !visible && "hidden",
        pinned ? "relative border-r" : "fixed inset-y-1 left-[calc(var(--sidebar-width-icon)+4px)] rounded-lg border motion-safe:animate-in motion-safe:fade-in motion-safe:slide-in-from-left-1",
      )}
    >
      <header className="mt-1.5 flex h-8 shrink-0 items-center gap-0.5 px-2.5">
        <span className="mr-auto px-1 text-[15px] font-[650] text-foreground">AM</span>
        <Button ref={search} variant="ghost" size="icon" aria-label={t("Search sessions")} onClick={onSearch}>
          <SearchIcon />
        </Button>
        <Button
          variant="ghost"
          size="icon"
          aria-label={t(pinned ? "Unpin session list" : "Pin session list")}
          title={t(pinned ? "Unpin session list" : "Pin session list")}
          aria-pressed={pinned}
          onClick={() => pinned ? close() : setPinned(true)}
        >
          <PanelLeftIcon />
        </Button>
      </header>
      <Button
        variant="ghost"
        disabled={!newChatUrl}
        render={newChatUrl ? <Link to={newChatUrl} /> : undefined}
        nativeButton={!newChatUrl}
        className="mx-2 mt-3 mb-2 justify-start px-1.5 font-[450]"
      >
        <MessageCirclePlusIcon />
        {t("New chat")}
      </Button>
      <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto overscroll-contain pb-3">
        {children}
      </div>
    </aside>
  </>
}
