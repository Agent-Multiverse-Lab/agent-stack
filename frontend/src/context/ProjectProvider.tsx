import { useEffect, useState, type ReactNode } from "react"
import { useNavigate } from "react-router"

import { listProjects, type ProjectResponse } from "@/api/project"
import { NewProjectDialog } from "@/components/new-project-dialog"
import { useAuth } from "@/context/AuthContext"
import { ProjectContext, type ProjectSource } from "@/context/projects"
import { useTranslation } from "@/i18n"

export function ProjectProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation()
  const { accessToken } = useAuth()
  const navigate = useNavigate()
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
    void navigate(id ? `/?project=${encodeURIComponent(id)}` : "/")
  }

  const refresh = () => setRevision((value) => value + 1)
  return (
    <ProjectContext.Provider value={{ projects, revision, loading, error, refresh, open: setSource, expanded, expand, choose }}>
      {children}
      {source && <NewProjectDialog source={source} onClose={() => setSource(null)} />}
    </ProjectContext.Provider>
  )
}
