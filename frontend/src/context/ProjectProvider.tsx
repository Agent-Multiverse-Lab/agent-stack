import { useEffect, useState, type ReactNode } from "react"
import { useLocation, useMatch, useNavigate } from "react-router"

import { listProjects, type ProjectResponse } from "@/api/project"
import { NewProjectDialog } from "@/components/new-project-dialog"
import { useAuth } from "@/context/AuthContext"
import { ProjectContext, type ProjectSource, type ThreadProject } from "@/context/projects"
import { useTranslation } from "@/i18n"

function chatUrl(id?: string | null) {
  return id ? `/?project=${encodeURIComponent(id)}` : "/"
}

export function ProjectProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const { accessToken } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const threadId = useMatch("/c/:threadId")?.params.threadId
  const [threadProject, setThreadProject] = useState<ThreadProject | null>(null)
  const [projects, setProjects] = useState<ProjectResponse[]>([])
  const [source, setSource] = useState<ProjectSource | null>(null)
  const [revision, setRevision] = useState(0)
  const [expanded, setExpanded] = useState(new Set<string>())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState("")

  useEffect(() => {
    if (!accessToken) return
    let active = true
    setLoading(true)
    setError("")
    listProjects().then((items) => { if (active) setProjects(items) })
      .catch((cause: unknown) => { if (active) setError(cause instanceof Error ? cause.message : t("Request failed")) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [accessToken, revision, t])

  function expand(id: string, show = true) {
    setExpanded((previous) => {
      const next = new Set(previous)
      if (show) next.add(id)
      else next.delete(id)
      return next
    })
  }

  function choose(id: string | null) {
    if (id) expand(id)
    const params = new URLSearchParams()
    if (id) params.set("project", id)
    const agentId = location.pathname === "/" && new URLSearchParams(location.search).get("agent_id")
    if (agentId) params.set("agent_id", agentId)
    void navigate({ pathname: "/", search: params.toString() })
  }

  // 列表跳转时先用随路由带来的归属，直达和刷新则由当前会话详情提供。
  const current = threadProject?.threadId === threadId ? threadProject : null
  const draftProject = location.pathname === "/" ? new URLSearchParams(location.search).get("project") : null
  const routeProject: string | null | undefined = threadId ? location.state?.projectId : draftProject
  const projectId = current?.projectId !== undefined ? current.projectId : routeProject
  // 普通会话也可能有隐式项目 ID，只有可选的项目才能用于新会话。
  const project = projects.find((item) => item.project_id === projectId)
  const resolving = (current !== null && projectId === undefined) || (Boolean(projectId) && !project && loading)
  const newChatUrl = resolving ? null : chatUrl(project?.project_id)
  const refresh = () => setRevision((value) => value + 1)
  return (
    <ProjectContext.Provider value={{ projects, revision, loading, error, refresh, open: setSource, expanded, expand, choose, newChatUrl, setThreadProject }}>
      {children}
      {source && <NewProjectDialog source={source} onClose={() => setSource(null)} />}
    </ProjectContext.Provider>
  )
}
