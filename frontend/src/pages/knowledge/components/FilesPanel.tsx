import { FileTypeIcon } from "@/components/common/FileTypeIcon"
import { Label } from "@/components/ui/label"
import { useEffect, useRef, useState } from "react"
import { ArrowDown, ArrowUp, ArrowUpDown, ArrowUpRight, Check, Download, FileText, Filter, FolderSearch, FolderUp, MoreHorizontal, Pencil, Rows3, Search, SlidersHorizontal, Sparkles, Trash2, Upload, X } from "lucide-react"
import { toast } from "sonner"

import { deleteKnowledgeFile, downloadKnowledgeFile, getKnowledgeSettings, processPendingFiles, listKnowledgeFiles, listKnowledgeTasks, saveKnowledgeFolder, startKnowledgeTask, updateKnowledgeFile, uploadKnowledgeFile } from "@/api/knowledge"
import { DocumentReader } from "@/components/common/DocumentReader"
import { Checkbox } from "@/components/ui/checkbox"
import { ALL_KNOWLEDGE_FILES, folderPath, FolderSelect, KnowledgeFolderSidebar } from "./KnowledgeFolderSidebar"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog"
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu"
import { Empty, EmptyDescription, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip"
import { useTranslation } from "@/i18n"
import { FileSearchDialog } from "./FileSearchDialog"
import { FileProcessingDialog } from "./FileProcessingDialog"
import { FileUploadDialog } from "./FileUploadDialog"
import { FileChunksDialog } from "@/pages/knowledge/components/FileChunksDialog"
import { formatDateTime, formatFileSize } from "@/pages/knowledge/lib/format"
import type { KnowledgeFile, KnowledgeFileStatus, KnowledgeFolder, KnowledgeOperation, KnowledgeProcessingOptions, KnowledgeTask, KnowledgeUploadOptions } from "@/api/knowledge"

const supported = new Set([
  "pdf", "doc", "docx",
  "txt", "md", "markdown", "json", "jsonl", "xml", "log", "rst",
  "csv", "xls", "xlsx", "pptx",
  "png", "jpg", "jpeg", "webp", "bmp", "gif", "tif", "tiff",
  "html", "htm", "zip"
])
const MAX_UPLOAD_SIZE = 100 * 1024 * 1024
const acceptedFiles = Array.from(supported, extension => `.${extension}`).join(",")
const PROCESSING: KnowledgeFileStatus[] = ["parsing", "indexing", "extracting"]
const canParse = (file: KnowledgeFile) => file.status === "uploaded" || file.status === "failed"
const canExtract = (file: KnowledgeFile) => file.status === "indexed" || file.status === "extracted"

type SortColumn = "name" | "size" | "status" | "updated"
type FileSort = { column: SortColumn; direction: "ascending" | "descending" }

const documentStatus = (file: KnowledgeFile) =>
  file.status === "extracting" || file.status === "extracted" ? "indexed" : file.status

function compareFiles(a: KnowledgeFile, b: KnowledgeFile, column: SortColumn) {
  switch (column) {
    case "name": return a.original_file_name.localeCompare(b.original_file_name, undefined, { numeric: true })
    case "size": return a.file_size - b.file_size
    case "status": return documentStatus(a).localeCompare(documentStatus(b))
    case "updated":
      return Date.parse(a.updated_at ?? a.created_at ?? "1970-01-01") - Date.parse(b.updated_at ?? b.created_at ?? "1970-01-01")
  }
}

export function FilesPanel({ kbId, settingsVersion = 0 }: { kbId: string; settingsVersion?: number }) {
  const { t } = useTranslation()
  const [files, setFiles] = useState<KnowledgeFile[]>([])
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [folderVersion, setFolderVersion] = useState(0)
  const [query, setQuery] = useState("")
  const [searchOpen, setSearchOpen] = useState(false)
  const [uploadOpen, setUploadOpen] = useState(false)
  const [processing, setProcessing] = useState<{ files: KnowledgeFile[]; operation: "parse" | "index" } | null>(null)
  const [uploading, setUploading] = useState(false)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [busyStatus, setBusyStatus] = useState<KnowledgeFileStatus | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState<KnowledgeFile | null>(null)
  const [chunksFile, setChunksFile] = useState<KnowledgeFile | null>(null)
  const [sort, setSort] = useState<FileSort | null>(null)
  const [statusFilter, setStatusFilter] = useState("all")
  const [previewOpen, setPreviewOpen] = useState(false)
  const [folderId, setFolderId] = useState<string | null>(ALL_KNOWLEDGE_FILES)
  const [folders, setFolders] = useState<KnowledgeFolder[]>([])
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [tasks, setTasks] = useState<KnowledgeTask[]>([])
  const [modelUnavailable, setModelUnavailable] = useState(false)
  const [taskPending, setTaskPending] = useState(false)
  function updateTasks(items: KnowledgeTask[]) {
    setTasks(items)
    setTaskPending(items.some(task => ["pending", "running"].includes(task.status)))
  }
  function handleFolderChange(next: string | null) {
    if (next !== folderId) setSelectedIds([])
    setFolderId(next)
  }
  function handleStatusFilterChange(next: string) {
    if (next !== statusFilter) setSelectedIds([])
    setStatusFilter(next)
  }
  function handleQueryChange(next: string) {
    if (next !== query) setSelectedIds([])
    setQuery(next)
  }
  function resetFilters() {
    if (statusFilter !== "all" || folderId !== ALL_KNOWLEDGE_FILES || query !== "") {
      setSelectedIds([])
    }
    setStatusFilter("all")
    setFolderId(ALL_KNOWLEDGE_FILES)
    setQuery("")
  }
  const [editFile, setEditFile] = useState<{ file: KnowledgeFile; name: string; folder: string | null } | null>(null)
  const [bulkDelete, setBulkDelete] = useState(false)
  const [metadataBusy, setMetadataBusy] = useState(false)
  const folderInput = useRef<HTMLInputElement>(null)
  const fileInput = useRef<HTMLInputElement>(null)
  const mutationRef = useRef(false)

  useEffect(() => {
    let active = true
    getKnowledgeSettings(kbId).then(settings => {
      if (active) setModelUnavailable(settings.embedding_available === false)
    }).catch(() => {
      // 模型状态查询失败时，文件列表和阅读器仍可独立使用。
    })
    return () => { active = false }
  }, [kbId, settingsVersion])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError("")
    Promise.all([listKnowledgeFiles(kbId), listKnowledgeTasks(kbId)])
      .then(([items, tasks]) => {
        if (!active) return
        setFiles(items)
        setSelectedIds((ids) => ids.filter((id) => items.some((file) => file.file_id === id)))
        updateTasks(tasks)
        setSelectedId((current) => items.some((file) => file.file_id === current) ? current : items[0]?.file_id ?? null)
      })
      .catch((caught: unknown) => { if (active) setError(caught instanceof Error ? caught.message : t("Request failed")) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [kbId, t, reload])

  const hasProcessing = taskPending || files.some((file) => PROCESSING.includes(file.status))
  useEffect(() => {
    if (!hasProcessing) return
    let active = true
    let inFlight = false
    const timer = window.setInterval(async () => {
      if (inFlight) return
      inFlight = true
      try {
        const [items, tasks] = await Promise.all([listKnowledgeFiles(kbId), listKnowledgeTasks(kbId)])
        if (active) {
          setFiles(items)
          setSelectedIds((ids) => ids.filter((id) => items.some((file) => file.file_id === id)))
          setSelectedId((current) => items.some((file) => file.file_id === current) ? current : items[0]?.file_id ?? null)
          updateTasks(tasks)
          setError("")
        }
      } catch (caught) {
        if (active) setError(caught instanceof Error ? caught.message : t("Request failed"))
      } finally { inFlight = false }
    }, 3000)
    return () => { active = false; window.clearInterval(timer) }
  }, [hasProcessing, kbId, t])

  const selectedFile = files.find((file) => file.file_id === selectedId) ?? null

  async function processPending(operation: "parse" | "index") {
    if (metadataBusy) return
    setMetadataBusy(true)
    try {
      await processPendingFiles(kbId, operation)
      setTaskPending(true)
      toast.success(t("Collection task submitted. Track progress in Tasks."))
    } catch (e) { toast.error(e instanceof Error ? e.message : t("Submission failed")) }
    finally { setMetadataBusy(false) }
  }

  async function refresh() {
    try {
      const [items, nextTasks] = await Promise.all([listKnowledgeFiles(kbId), listKnowledgeTasks(kbId)])
      setFiles(items)
      setSelectedIds(ids => ids.filter(id => items.some(file => file.file_id === id)))
      updateTasks(nextTasks)
      setError("")
      setSelectedId((current) => items.some((file) => file.file_id === current) ? current : items[0]?.file_id ?? null)
    } catch (caught) { setError(caught instanceof Error ? caught.message : t("Request failed")) }
  }

  const uploadTarget = folderId === ALL_KNOWLEDGE_FILES ? null : folderId

  async function handleUpload(selected: File[], destination = uploadTarget, options?: KnowledgeUploadOptions) {
    if (!selected.length || mutationRef.current) return selected
    const failed: File[] = []
    mutationRef.current = true
    setUploading(true)
    try {
      const knownFolders = [...folders]
      let uploadedCount = 0
      let createdFolder = false
      for (const file of selected) {
        const dotIndex = file.name.lastIndexOf(".")
        const extension = dotIndex > 0 ? file.name.slice(dotIndex + 1).toLowerCase() : ""
        if (!supported.has(extension)) {
          toast.warning(t("{{file}} is not a supported source type.", { file: file.name }))
          failed.push(file)
          continue
        }
        if (file.size === 0) {
          toast.warning(t("{{file}} is empty and cannot be uploaded.", { file: file.name }))
          failed.push(file)
          continue
        }
        if (file.size > MAX_UPLOAD_SIZE) {
          toast.warning(t("{{file}} exceeds the 100 MB size limit.", { file: file.name }))
          failed.push(file)
          continue
        }
        try {
          let target = destination
          const segments = (file.webkitRelativePath || "").split("/").filter(Boolean).slice(0, -1)
          for (const name of segments) {
            let folder = knownFolders.find(item => item.name === name && item.parent_id === target)
            if (!folder) {
              folder = await saveKnowledgeFolder(kbId, { name, parent_id: target })
              knownFolders.push(folder)
              createdFolder = true
            }
            target = folder.folder_id
          }
          if (options) await uploadKnowledgeFile(kbId, file, target, options)
          else await uploadKnowledgeFile(kbId, file, target)
          uploadedCount += 1
        } catch (caught) {
          failed.push(file)
          toast.error(caught instanceof Error ? caught.message : t("Request failed"))
        }
      }
      if (createdFolder) {
        setFolders(knownFolders)
        setFolderVersion(value => value + 1)
      }
      if (uploadedCount > 0) {
        await refresh()
        toast.success(t("Successfully uploaded {{files}} file(s)", { files: uploadedCount }))
      }
      return failed
    } finally { mutationRef.current = false; setUploading(false) }
  }

  async function runOperation(file: KnowledgeFile, status: KnowledgeFileStatus) {
    if (mutationRef.current || PROCESSING.includes(file.status)) return
    if (status === "parsing" && !canParse(file)) return
    if (status === "indexing" && file.status !== "parsed") return
    if (status === "extracting" && !canExtract(file)) return
    mutationRef.current = true
    setBusyId(file.file_id)
    setBusyStatus(status)
    try {
      await startKnowledgeTask(kbId, status === "parsing" ? "parse" : status === "indexing" ? "index" : "extract", [file.file_id])
      setTaskPending(true)
      toast.success(t("Task submitted. Check progress in Tasks."))
    } catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Request failed")) }
    finally { await refresh(); mutationRef.current = false; setBusyId(null); setBusyStatus(null) }
  }

  async function handleDelete() {
    if (!confirmDelete || mutationRef.current || PROCESSING.includes(confirmDelete.status)) return
    mutationRef.current = true
    setDeleting(true)
    try {
      await deleteKnowledgeFile(kbId, confirmDelete.file_id)
      toast.success(t("File deleted"))
      setConfirmDelete(null)
      await refresh()
    } catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Request failed")) }
    finally { mutationRef.current = false; setDeleting(false) }
  }

  async function runBatch(operation: KnowledgeOperation, params?: KnowledgeProcessingOptions) {
    const ids = processing ? processing.files.map(file => file.file_id) : selectedIds
    if (!ids.length || metadataBusy) return
    setMetadataBusy(true)
    try {
      if (params) await startKnowledgeTask(kbId, operation, ids, params)
      else await startKnowledgeTask(kbId, operation, ids)
      setTaskPending(true)
      setSelectedIds(current => current.filter(id => !ids.includes(id)))
      setBulkDelete(false)
      setProcessing(null)
      toast.success(t(params ? "Task submitted. Check progress in Tasks." : "Batch task submitted"))
    } catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Failed to submit task")) }
    finally { setMetadataBusy(false) }
  }
  async function saveFile(event: React.FormEvent) {
    event.preventDefault()
    if (!editFile || metadataBusy) return
    setMetadataBusy(true)
    try {
      await updateKnowledgeFile(kbId, editFile.file.file_id, { name: editFile.name, folder_id: editFile.folder })
      setEditFile(null); await refresh()
    } catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Failed to update file")) }
    finally { setMetadataBusy(false) }
  }
  async function download(file: KnowledgeFile) {
    try { await downloadKnowledgeFile(kbId, file) }
    catch (caught) { toast.error(caught instanceof Error ? caught.message : t("Download failed")) }
  }

  const isBusy = (file: KnowledgeFile) => uploading || busyId !== null || deleting || PROCESSING.includes(file.status)
  const fileStatus = (file: KnowledgeFile) => busyId === file.file_id && busyStatus ? { ...file, status: busyStatus } : file
  const statusMatches = (file: KnowledgeFile) => {
    if (statusFilter === "all") return true
    if (statusFilter === "processing") return PROCESSING.includes(file.status)
    if (statusFilter === "indexed") return ["indexed", "extracting", "extracted"].includes(file.status)
    if (statusFilter === "graph_failed") return graphFailure(file)
    if (statusFilter === "index_failed") return indexFailure(file)
    return file.status === statusFilter
  }
  const lastOperations = new Map<string, KnowledgeTask["operation"]>()
  for (const task of tasks) {
    for (const result of task.results) {
      if (result.file_id && !lastOperations.has(result.file_id)) lastOperations.set(result.file_id, task.operation)
    }
  }
  const graphFailure = (file: KnowledgeFile) =>
    file.status === "indexed" && !!file.error_message && lastOperations.get(file.file_id) !== "parse"

  const indexFailure = (file: KnowledgeFile) =>
    file.status === "parsed" && !!file.error_message && lastOperations.get(file.file_id) === "index"

  const visibleFiles = files.filter((file) => (folderId === ALL_KNOWLEDGE_FILES || (file.folder_id ?? null) === folderId) && file.original_file_name.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase()) && statusMatches(file))
  if (sort) {
    const order = sort.direction === "ascending" ? 1 : -1
    visibleFiles.sort((a, b) => order * compareFiles(a, b, sort.column))
  }

  function sortHeader(column: SortColumn, label: string, className: string) {
    const direction = sort?.column === column ? sort.direction : undefined
    const Icon = direction === "ascending" ? ArrowUp : direction === "descending" ? ArrowDown : ArrowUpDown
    return (
      <TableHead className={className} aria-sort={direction}>
        <Button variant="ghost" size="sm" className="-ml-2 text-[11px] text-muted-foreground aria-pressed:text-foreground"
          aria-pressed={!!direction}
          onClick={() => setSort(direction === "descending" ? null : {
            column, direction: direction === "ascending" ? "descending" : "ascending"
          })}>
          {label}<Icon className="size-3" />
        </Button>
      </TableHead>
    )
  }

  const isReading = previewOpen && !!selectedFile
  const indexedCount = files.filter((file) => ["indexed", "extracting", "extracted"].includes(file.status)).length

  const pendingIndex = files.filter(file => file.status === "parsed").length
  const pendingParse = files.filter(canParse).length
  const graphFailed = files.filter(graphFailure).length
  const indexFailed = files.filter(indexFailure).length
  const selected = files.filter(file => selectedIds.includes(file.file_id))
  const batchOperation = selected.every(canParse) ? "parse" : selected.every(file => file.status === "parsed") ? "index" : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border px-(--page-padding) py-2.5">
        <div className="flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
          <Button variant={statusFilter === "all" ? "secondary" : "ghost"} size="sm" onClick={resetFilters}>
            <span className="font-medium text-foreground">{t("All documents")}</span>
            {!loading && <Badge variant="secondary" className="rounded-md tabular-nums">{files.length}</Badge>}
          </Button>
          <Button variant={statusFilter === "indexed" ? "secondary" : "ghost"} size="sm" onClick={() => handleStatusFilterChange(statusFilter === "indexed" ? "all" : "indexed")}>{t("{{count}} indexed", { count: indexedCount })}</Button>
          {([["parsed", t("Parsed"), pendingIndex], ["failed", t("Parse failed"), files.filter(file => file.status === "failed").length], ["index_failed", t("Index failed"), indexFailed], ["graph_failed", t("Graph failed"), graphFailed]] as const).map(([key, label, count]) =>
            count > 0 && <Button key={key} size="sm" variant={statusFilter === key ? "secondary" : "ghost"} onClick={() => handleStatusFilterChange(statusFilter === key ? "all" : key)}>{label} {count}</Button>
          )}
          <span aria-hidden="true" className="text-border">|</span>
          <span>{t("Size")}: {formatFileSize(files.reduce((sum, file) => sum + file.file_size, 0))}</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <DropdownMenu>
            <DropdownMenuTrigger
              render={<Button variant={statusFilter === "all" ? "ghost" : "secondary"} size="icon" />}
              aria-label={t("Filter by status")}
              title={t("Filter by status")}
              aria-pressed={statusFilter !== "all"}
            >
              <Filter />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {[
                ["all", t("All statuses"), files.length],
                ["uploaded", t("Uploaded"), files.filter(file => file.status === "uploaded").length],
                ["parsed", t("Parsed"), pendingIndex],
                ["indexed", t("Indexed"), indexedCount],
                ["processing", t("Processing"), files.filter(file => PROCESSING.includes(file.status)).length],
                ["failed", t("Failed"), files.filter(file => file.status === "failed").length],
                ["index_failed", t("Index failed"), indexFailed],
                ["graph_failed", t("Graph failed"), graphFailed]
              ].map(([value, label, count]) => (
                <DropdownMenuItem key={value} onClick={() => handleStatusFilterChange(String(value))}>
                  {statusFilter === value ? <Check /> : <span className="size-3.5" />}
                  {label}
                  <span aria-hidden="true" className="ml-auto pl-4 text-xs text-muted-foreground tabular-nums">{count}</span>
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
          <div role="search" className="relative w-40 xl:w-48">
            <Button variant="ghost" size="icon-xs" className="absolute top-1/2 left-1.5 -translate-y-1/2 text-muted-foreground"
              aria-label={t("Search all folders")} title={t("Search all folders")} onClick={() => setSearchOpen(true)}>
              <FolderSearch />
            </Button>
            <Input
              value={query}
              onChange={(event) => handleQueryChange(event.target.value)}
              onKeyDown={event => { if (event.key === "Enter" && !event.nativeEvent.isComposing) setSearchOpen(true) }}
              placeholder={t("Search files")}
              aria-label={t("Search files")}
              className="h-8 pl-9 pr-8"
            />
            {query && (
              <Button
                variant="ghost"
                size="icon-xs"
                className="absolute right-1.5 top-1/2 -translate-y-1/2"
                aria-label={t("Clear search")}
                onClick={() => handleQueryChange("")}
              >
                <X />
              </Button>
            )}
          </div>
          {pendingParse > 0 && <Button variant="outline" size="sm" disabled={metadataBusy} onClick={() => processPending("parse")}>{t("Parse pending")}</Button>}
          {pendingIndex > 0 && <Button variant="outline" size="sm" disabled={metadataBusy || modelUnavailable} onClick={() => processPending("index")}>{t("Index pending")}</Button>}
          <div className="flex gap-px">
          <Button
            className="h-8 gap-1.5 rounded-r-none"
            onClick={() => fileInput.current?.click()}
            disabled={uploading || busyId !== null || deleting}
          >
            {uploading ? <Spinner /> : <Upload />}
            {t("Upload files")}
          </Button>
          <Button size="icon-sm" className="h-8 rounded-l-none" disabled={uploading || busyId !== null || deleting}
            aria-label={t("Upload options")} title={t("Upload options")} onClick={() => setUploadOpen(true)}>
            <SlidersHorizontal />
          </Button>
          </div>
          <Button variant="outline" size="sm" disabled={uploading} onClick={() => folderInput.current?.click()}><FolderUp />{t("Upload folder")}</Button>
          <Input ref={folderInput} type="file" multiple {...{ webkitdirectory: "" }} className="hidden" aria-label={t("Choose folder to upload")} onChange={event => { void handleUpload(Array.from(event.target.files ?? [])); event.target.value = "" }} />
          <Input
            ref={fileInput}
            type="file"
            multiple
            accept={acceptedFiles}
            aria-label={t("Choose files to upload")}
            className="hidden"
            onChange={(event) => {
              handleUpload(Array.from(event.target.files ?? []))
              event.target.value = ""
            }}
          />
        </div>
      </div>
      {modelUnavailable && (
        <p role="alert" className="border-b border-border px-(--page-padding) py-2 text-xs text-destructive">
          {t("The bound embedding model is disabled or unavailable. You can still parse, read, and download files. Restore the model before indexing or extracting graphs.")}
        </p>
      )}
      {searchOpen && <FileSearchDialog files={files} folders={folders} initialQuery={query}
        onClose={() => setSearchOpen(false)} onChoose={file => {
          resetFilters()
          setSelectedIds([])
          setFolderId(file.folder_id ?? null)
          setSelectedId(file.file_id)
          setPreviewOpen(true)
          setSearchOpen(false)
        }} />}
      {uploadOpen && <FileUploadDialog initialFolder={uploadTarget} folders={folders} accept={acceptedFiles}
        busy={uploading} modelUnavailable={modelUnavailable} onUpload={handleUpload} onClose={() => setUploadOpen(false)} />}
      {processing && <FileProcessingDialog {...processing} modelUnavailable={modelUnavailable} busy={metadataBusy}
        onSubmit={params => runBatch(processing.operation, params)} onClose={() => setProcessing(null)} />}
      {selectedIds.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-b border-border px-(--page-padding) py-2">
          <span className="mr-2 text-xs">{t("{{count}} files selected", { count: selectedIds.length })}</span>
          {([["parse", t("Batch parse")], ["index", t("Batch index")], ["extract", t("Batch extract")]] as const).map(([operation, label]) => (
            <Button key={operation} variant="outline" size="sm" disabled={metadataBusy || (modelUnavailable && operation !== "parse")}
              onClick={() => runBatch(operation)}>{label}</Button>
          ))}
          {batchOperation && (
            <Button variant="outline" size="sm" disabled={metadataBusy || selected.some(isBusy) || (modelUnavailable && batchOperation === "index")}
              onClick={() => setProcessing({ operation: batchOperation, files: selected })}>
              <SlidersHorizontal />{t("Processing options")}
            </Button>
          )}
          <Button variant="destructive" size="sm" disabled={metadataBusy} onClick={() => setBulkDelete(true)}>{t("Batch delete")}</Button>
          <Button variant="ghost" size="sm" onClick={() => setSelectedIds([])}>{t("Clear selection")}</Button>
        </div>
      )}
      <div className="flex min-h-0 flex-1">
      <KnowledgeFolderSidebar kbId={kbId} selected={folderId} onSelect={handleFolderChange} onLoaded={setFolders} version={reload + folderVersion} />
      {loading ? (
        <div className="grid flex-1 place-items-center text-muted-foreground" role="status" aria-label={t("Loading files")}>
          <Spinner className="size-6" />
        </div>
      ) : error && !files.length ? (
        <Empty className="flex-1">
          <EmptyTitle>{t("Unable to load files")}</EmptyTitle>
          <EmptyDescription role="alert">{error}</EmptyDescription>
          <Button variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button>
        </Empty>
      ) : (
        <div className={`grid min-h-0 flex-1 overflow-hidden ${previewOpen && selectedFile ? "grid-rows-2 lg:grid-rows-1 lg:grid-cols-[minmax(0,1.15fr)_minmax(320px,0.85fr)]" : "grid-cols-1"}`}>
          <section className="flex min-h-0 min-w-0 flex-col" aria-label={t("Documents")}>
            {error && (
              <div role="alert" className="flex items-center justify-between gap-3 border-b border-border px-4 py-2 text-xs text-destructive">
                <span>{error}</span>
                <Button variant="ghost" size="sm" onClick={refresh}>{t("Retry")}</Button>
              </div>
            )}
            <div className="min-h-0 flex-1 overflow-auto">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="w-9 px-2"><Checkbox aria-label={t("Select all visible files")} checked={visibleFiles.length > 0 && visibleFiles.every(file => selectedIds.includes(file.file_id))} onCheckedChange={value => setSelectedIds(value === true ? visibleFiles.map(file => file.file_id) : [])} /></TableHead>
                    {sortHeader("name", t("Document"), "h-11 px-4")}
                    {sortHeader("size", t("Size"), "h-11 w-24 px-2")}
                    {sortHeader("status", t("Status"), "h-11 w-24 px-2")}
                    <TableHead className="h-11 w-24 px-2 text-[11px] font-normal text-muted-foreground">{t("Graph")}</TableHead>
                    {!isReading && sortHeader("updated", t("Updated"), "h-11 w-36 px-2")}
                    <TableHead className="w-10 px-2"><span className="sr-only">{t("Actions")}</span></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {visibleFiles.length ? (
                    visibleFiles.map((file) => (
                      <TableRow key={file.file_id} className={previewOpen && selectedId === file.file_id ? "bg-selection/60 hover:bg-selection" : ""}>
                        <TableCell className="px-2"><Checkbox aria-label={t("Select {{name}}", { name: file.original_file_name })} checked={selectedIds.includes(file.file_id)} onCheckedChange={value => setSelectedIds(ids => value === true ? (ids.includes(file.file_id) ? ids : [...ids, file.file_id]) : ids.filter(id => id !== file.file_id))} /></TableCell>
                        <TableCell className="min-w-40 max-w-0 py-3 pl-4 pr-1">
                          <Button
                            variant="ghost"
                            className="h-auto w-full justify-start gap-3 px-1 py-1 text-left"
                            aria-current={previewOpen && selectedId === file.file_id ? "true" : undefined}
                            onClick={() => {
                              setSelectedId(file.file_id)
                              setPreviewOpen(true)
                            }}
                          >
                            <span className="grid size-9 shrink-0 place-items-center rounded-md border border-border bg-card text-primary">
                              <FileTypeIcon name={file.original_file_name} className="size-5" />
                            </span>
                            <span className="min-w-0">
                              <span className="block truncate text-[13px] font-medium" title={file.original_file_name}>
                                {file.original_file_name}
                              </span>
                              <span className="mt-1 block text-[10px] text-muted-foreground">
                                {file.original_file_name.split(".").pop()?.toUpperCase()}
                              </span>
                            </span>
                          </Button>
                        </TableCell>
                        <TableCell className="w-24 px-2 text-[11px] text-muted-foreground tabular-nums">
                          {formatFileSize(file.file_size)}
                        </TableCell>
                        <TableCell className="w-24 px-2">
                          <StatusBadge file={{ ...file, status: documentStatus(fileStatus(file)) }} />
                        </TableCell>
                        <TableCell className="w-24 px-2 text-xs text-muted-foreground">
                          {fileStatus(file).status === "extracting" ? t("Extracting…") : file.status === "extracted" ? t("Built") :
                            graphFailure(file) ?
                              <Button variant="ghost" size="sm" className="text-destructive" disabled={isBusy(file) || modelUnavailable} title={file.error_message ?? undefined} onClick={() => runOperation(file, "extracting")}>{t("Retry extraction")}</Button>
                              : file.status === "indexed" ? t("Not built") : "—"}
                        </TableCell>
                        {!isReading && <TableCell className="w-36 px-2 text-[11px] text-muted-foreground">
                          {formatDateTime(file.updated_at ?? file.created_at)}
                        </TableCell>}
                        <TableCell className="px-2">
                          <DropdownMenu>
                            <DropdownMenuTrigger
                              render={<Button variant="ghost" size="icon-sm" />}
                              aria-label={t("Open file actions")}
                              title={file.original_file_name}
                            >
                              <MoreHorizontal />
                            </DropdownMenuTrigger>
                            <DropdownMenuContent align="end">
                              <DropdownMenuItem onClick={() => { setSelectedId(file.file_id); setPreviewOpen(true) }}>
                                <FileText />{t("File preview")}
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => download(file)}><Download />{t("Download original")}</DropdownMenuItem>
                              <DropdownMenuItem disabled={isBusy(file)} onClick={() => setEditFile({ file, name: file.original_file_name, folder: file.folder_id ?? null })}><Pencil />{t("Rename or move")}</DropdownMenuItem>
                              <DropdownMenuItem disabled={isBusy(file) || !canParse(file)} onClick={() => runOperation(file, "parsing")}>
                                <FileText />{t("Parse file")}
                              </DropdownMenuItem>
                              <DropdownMenuItem disabled={isBusy(file) || modelUnavailable || file.status !== "parsed"} onClick={() => runOperation(file, "indexing")}>
                                <Search />{t("Build index")}
                              </DropdownMenuItem>
                              {(canParse(file) || file.status === "parsed") && (
                                <DropdownMenuItem disabled={isBusy(file) || metadataBusy || (file.status === "parsed" && modelUnavailable)}
                                  onClick={() => setProcessing({ operation: canParse(file) ? "parse" : "index", files: [file] })}>
                                  <SlidersHorizontal />{t("Processing options")}
                                </DropdownMenuItem>
                              )}
                              <DropdownMenuItem disabled={isBusy(file) || modelUnavailable || !canExtract(file)} onClick={() => runOperation(file, "extracting")}>
                                <Sparkles />{t("Extract graph")}
                              </DropdownMenuItem>
                              <DropdownMenuItem disabled={!canExtract(file)} onClick={() => setChunksFile(file)}>
                                <Rows3 />{t("View chunks")}
                              </DropdownMenuItem>
                              <DropdownMenuItem variant="destructive" disabled={isBusy(file)} onClick={() => setConfirmDelete(file)}>
                                <Trash2 />{t("Delete file")}
                              </DropdownMenuItem>
                            </DropdownMenuContent>
                          </DropdownMenu>
                        </TableCell>
                      </TableRow>
                    ))
                  ) : files.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={isReading ? 6 : 7} className="h-48 text-center text-xs text-muted-foreground">
                        {t("No documents yet")}
                      </TableCell>
                    </TableRow>
                  ) : (
                    <TableRow>
                      <TableCell colSpan={isReading ? 6 : 7} className="h-48 text-center text-xs text-muted-foreground">
                        <div className="flex flex-col items-center justify-center gap-2">
                          <p>{t("No matching documents")}</p>
                          <Button variant="ghost" size="sm" onClick={() => handleQueryChange("")}>{t("Clear search")}</Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </div>
          </section>
          {previewOpen && selectedFile && (
            <section className="flex min-h-0 min-w-0 flex-col border-t border-border bg-background lg:border-l lg:border-t-0" aria-label={t("Document preview")}>
              <header className="shrink-0 border-b border-border px-5 py-4">
                <div className="mb-3 flex items-center justify-between">
                  <div className="flex items-center gap-2 text-[10px] font-medium tracking-[0.12em] text-muted-foreground uppercase">
                    <FileText className="size-3.5" />{t("Document preview")} {formatDateTime(selectedFile.updated_at ?? selectedFile.created_at)}
                  </div>
                  <Button variant="ghost" size="icon-xs" aria-label={t("Close preview")} onClick={() => setPreviewOpen(false)}>
                    <X className="size-3.5" />
                  </Button>
                </div>
                <h3 className="truncate text-sm font-medium" title={selectedFile.original_file_name}>{selectedFile.original_file_name}</h3>
                <p className="mt-1 truncate text-xs text-muted-foreground">
                  {folderPath(folders, selectedFile.folder_id, t("Root folder"))} · {formatFileSize(selectedFile.file_size)}
                </p>
                <div className="mt-3 flex flex-wrap items-center gap-2">
                  <StatusBadge file={fileStatus(selectedFile)} />
                  {canParse(selectedFile) && (
                    <Button variant="outline" size="sm" disabled={isBusy(selectedFile)} onClick={() => runOperation(selectedFile, "parsing")}>
                      {t("Parse file")}<ArrowUpRight />
                    </Button>
                  )}
                  {selectedFile.status === "parsed" && (
                    <Button variant="outline" size="sm" disabled={isBusy(selectedFile) || modelUnavailable} onClick={() => runOperation(selectedFile, "indexing")}>
                      {t("Build index")}<ArrowUpRight />
                    </Button>
                  )}
                  {selectedFile.status === "indexed" && (
                    <Button variant="outline" size="sm" disabled={isBusy(selectedFile) || modelUnavailable} onClick={() => runOperation(selectedFile, "extracting")}>
                      <Sparkles />{t("Extract graph")}
                    </Button>
                  )}
                  {canExtract(selectedFile) && (
                    <Button variant="outline" size="sm" onClick={() => setChunksFile(selectedFile)}>
                      <Rows3 />{t("View chunks")}
                    </Button>
                  )}
                </div>
                {selectedFile.error_message && <p className="mt-3 text-xs leading-5 text-destructive" role="alert">{selectedFile.error_message}</p>}
              </header>
              <DocumentReader key={selectedFile.markdown_object_name ?? selectedFile.file_id} kbId={kbId}
                fileId={selectedFile.file_id} file={selectedFile} onChange={() => { setTaskPending(true); void refresh() }} />
            </section>
          )}
        </div>
      )}
      </div>
      <Dialog open={!!editFile} onOpenChange={open => { if (!open && !metadataBusy) setEditFile(null) }}><DialogContent><DialogHeader><DialogTitle>{t("Edit file")}</DialogTitle></DialogHeader>{editFile && <form onSubmit={saveFile} className="grid gap-4"><Label className="grid gap-2 text-sm">{t("File name")}<Input required value={editFile.name} onChange={e => setEditFile({ ...editFile, name: e.target.value })} /></Label><Label className="grid gap-2 text-sm">{t("Folder")}<FolderSelect folders={folders} value={editFile.folder} onChange={folder => setEditFile({ ...editFile, folder })} /></Label><DialogFooter><Button type="button" variant="outline" onClick={() => setEditFile(null)}>{t("Cancel")}</Button><Button disabled={metadataBusy}>{t("Save")}</Button></DialogFooter></form>}</DialogContent></Dialog>
      <Dialog open={bulkDelete} onOpenChange={setBulkDelete}><DialogContent><DialogHeader><DialogTitle>{t("Delete {{count}} selected files?", { count: selectedIds.length })}</DialogTitle><DialogDescription>{t("Original files, parsed content, and indexes will be permanently deleted. Per-file results are recorded in Tasks.")}</DialogDescription></DialogHeader><DialogFooter><Button variant="outline" onClick={() => setBulkDelete(false)}>{t("Cancel")}</Button><Button variant="destructive" disabled={metadataBusy} onClick={() => runBatch("delete")}>{t("Delete selected files")}</Button></DialogFooter></DialogContent></Dialog>
      <FileChunksDialog
        kbId={kbId}
        fileId={chunksFile?.file_id ?? null}
        fileName={chunksFile?.original_file_name}
        open={chunksFile !== null}
        onOpenChange={(open) => { if (!open) setChunksFile(null) }}
      />
      <Dialog open={confirmDelete !== null} onOpenChange={(open) => { if (!open && !deleting) setConfirmDelete(null) }}><DialogContent><DialogHeader><DialogTitle>{t("Delete this file?")}</DialogTitle><DialogDescription>{t("{{name}} will be permanently deleted.", { name: confirmDelete?.original_file_name })}</DialogDescription></DialogHeader><DialogFooter><Button variant="ghost" disabled={deleting} onClick={() => setConfirmDelete(null)}>{t("Cancel")}</Button><Button variant="destructive" disabled={deleting} onClick={handleDelete}>{deleting && <Spinner />}{t("Delete file")}</Button></DialogFooter></DialogContent></Dialog>
    </div>
  )
}

function StatusBadge({ file }: { file: KnowledgeFile }) {
  const { t } = useTranslation()
  const variant = file.status === "failed" ? "destructive" : ["extracted", "indexed"].includes(file.status) ? "success" : "default"
  const label = file.status === "extracting" ? t("Extracting…") : file.status === "indexing" ? t("Indexing…") : file.status === "parsing" ? t("Parsing…") : t(file.status.charAt(0).toUpperCase() + file.status.slice(1))
  const badge = <Badge variant={variant} className="h-5 rounded-md px-1.5 text-[10px] font-normal">{PROCESSING.includes(file.status) && <Spinner className="size-3" />}{label}</Badge>
  if (file.status === "failed" && file.error_message) return <Tooltip><TooltipTrigger render={badge} /><TooltipContent className="max-w-80">{file.error_message}</TooltipContent></Tooltip>
  return badge
}
