import { createContext, useContext } from "react"

import type { ProjectResponse } from "@/api/project"

export type ProjectSource = "folder" | "history"
export type ThreadProject = { threadId: string; projectId: string | null | undefined }

export const ProjectContext = createContext<{
  projects: ProjectResponse[]
  loading: boolean
  error: string
  revision: number
  refresh: () => void
  open: (source: ProjectSource) => void
  expanded: Set<string>
  expand: (id: string, show?: boolean) => void
  choose: (id: string | null) => void
  newChatUrl: string | null
  setThreadProject: (value: ThreadProject | null) => void
} | null>(null)

export function useProjects() {
  const context = useContext(ProjectContext)
  if (!context) throw new Error("ProjectProvider is missing")
  return context
}
