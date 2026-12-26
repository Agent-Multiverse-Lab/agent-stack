import { useEffect, useState } from "react"
import { ArrowLeft, ChevronRight, Folder } from "lucide-react"

import { listSandboxWorkspace, WORKSPACE_ROOT, type SandboxWorkspaceResponse } from "@/api/sandbox"
import { NewFolder } from "@/components/common/new-folder"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"

export function ProjectDirectory({ path, onChange, disabled }: {
  path: string
  onChange: (path: string) => void
  disabled: boolean
}) {
  const { t } = useTranslation()
  const [tree, setTree] = useState<SandboxWorkspaceResponse | null>(null)
  const [error, setError] = useState("")
  const [revision, setRevision] = useState(0)
  const current = path ? `${WORKSPACE_ROOT}/${path}` : WORKSPACE_ROOT

  useEffect(() => {
    let active = true
    listSandboxWorkspace("@personal", current).then((response) => {
      if (active) setTree(response)
    }).catch((cause: unknown) => {
      if (active) setError(cause instanceof Error ? cause.message : t("Request failed"))
    })
    return () => { active = false }
  }, [current, revision, t])

  function select(absolute: string) {
    setError("")
    setTree(null)
    onChange(absolute.slice(WORKSPACE_ROOT.length + 1))
  }

  const folders = tree?.entries.filter((entry) => entry.kind === "directory")
  return (
    <fieldset disabled={disabled} className="mt-4 min-w-0">
      <legend className="text-sm font-medium">{t("Project folder")}</legend>
      <p className="my-1 text-xs text-muted-foreground">{t("Choose a folder or stay at the root to create a new project folder. All chats in this project share its files.")}</p>
      <div className="mt-2 overflow-hidden rounded-lg border">
        <div className="flex items-center gap-2 border-b bg-muted/40 px-2 py-1">
          <Button type="button" size="icon-sm" variant="ghost" disabled={!path} aria-label={t("Go to parent folder")}
            onClick={() => select(current.slice(0, current.lastIndexOf("/")))}><ArrowLeft /></Button>
          <span title={current} className="min-w-0 flex-1 truncate text-sm font-medium">{path || t("Workspace")}</span>
          <NewFolder parent={current} onCreated={select} />
        </div>
        <div className="max-h-48 min-h-24 overflow-auto p-1">
          {error ? <div role="alert" className="p-2 text-sm text-destructive">{error}
            <Button type="button" variant="ghost" onClick={() => { setError(""); setRevision(revision + 1) }}>{t("Retry")}</Button>
          </div> : !folders ? <Spinner className="mx-auto my-6" /> : folders.length ? folders.map((folder) => (
            <Button key={folder.path} type="button" variant="ghost" className="w-full justify-start" onClick={() => select(folder.path)}>
              <Folder /><span className="flex-1 truncate text-left">{folder.name}</span><ChevronRight />
            </Button>
          )) : <p className="py-6 text-center text-sm text-muted-foreground">{t("No subfolders")}</p>}
        </div>
      </div>
    </fieldset>
  )
}
