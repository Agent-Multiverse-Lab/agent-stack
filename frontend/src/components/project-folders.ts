import { listSandboxWorkspace, WORKSPACE_ROOT } from "@/api/sandbox"

export type FolderListing = {
  columns: { path: string; names: string[] }[]
  match?: string
}

export function workspacePath(path: string) {
  return path ? `${WORKSPACE_ROOT}/${path}` : WORKSPACE_ROOT
}

export function childPath(parent: string, name: string) {
  return parent ? `${parent}/${name}` : name
}

// 目录以个人空间为根。手动输入的路径只用于匹配，逐层命中后才读取下一层。
export async function listProjectFolders(
  path: string, draft: string | null, showHidden: boolean, signal: AbortSignal,
): Promise<FolderListing> {
  async function column(parent: string) {
    const { entries } = await listSandboxWorkspace("@personal", workspacePath(parent), signal)
    signal.throwIfAborted()
    const names = entries
      .filter((entry) => entry.kind === "directory" && (showHidden || !entry.name.startsWith(".")))
      .map((entry) => entry.name)
    return { path: parent, names }
  }

  if (draft === null) {
    if (!path) return { columns: [await column("")], match: "" }
    const parts = path.split("/")
    const name = parts.pop()!
    const [siblings, children] = await Promise.all([column(parts.join("/")), column(path)])
    if (!siblings.names.includes(name)) return { columns: [await column("")], match: "" }
    return { columns: [siblings, children], match: path }
  }

  const input = draft.trim()
  const parts = input.split("/").filter(Boolean)
  const prefix = input.endsWith("/") ? "" : parts.pop() ?? ""
  const root = await column("")
  let current = root
  let parent
  for (const name of parts) {
    if (!current.names.includes(name)) return { columns: [root] }
    parent = current
    current = await column(childPath(current.path, name))
  }
  if (!prefix) return { columns: parent ? [parent, current] : [current], match: current.path }

  const query = prefix.toLocaleLowerCase()
  const names = current.names.filter((name) => name.toLocaleLowerCase().startsWith(query))
  return {
    columns: names.length ? [{ path: current.path, names }] : [root],
    match: names.includes(prefix) ? childPath(current.path, prefix) : undefined,
  }
}
