import { useEffect, useMemo, useRef, useState } from "react"
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
} from "d3-force"
import type { SimulationNodeDatum } from "d3-force"
import { select } from "d3-selection"
import { zoom, zoomIdentity } from "d3-zoom"
import type { ZoomBehavior } from "d3-zoom"
import { LocateFixed, Maximize, Minus, Network, Plus, Search, X } from "lucide-react"
import { SourceButton } from "@/components/common/DocumentReader"
import { getKnowledgeGraph, listKnowledgeFiles, searchKnowledgeEntities } from "@/api/knowledge"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { KnowledgeEntityHit, KnowledgeGraphResponse } from "@/api/knowledge"
import { formatScore } from "@/pages/knowledge/lib/format"
import { GraphFilters } from "./GraphFilters"
import { allGraph, graphOptions, projectGraph, type GraphScope } from "./graphView"

const DEFAULT_SIZE = { width: 800, height: 600 }

interface PositionedNode extends SimulationNodeDatum {
  entity_id: string
  name: string
  type: string
  description: string
  file_id: string
}

export function GraphPanel({ kbId }: { kbId: string }) {
  const { t } = useTranslation()
  const [graph, setGraph] = useState<KnowledgeGraphResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState("")
  const [reload, setReload] = useState(0)
  const [searchError, setSearchError] = useState("")
  const [hasSearched, setHasSearched] = useState(false)
  const [size, setSize] = useState(DEFAULT_SIZE)
  const [hops, setHops] = useState(2)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [relationId, setRelationId] = useState<string | null>(null)
  const [files, setFiles] = useState(new Map<string, string>())
  const [scope, setScope] = useState<GraphScope>(allGraph)
  const [hits, setHits] = useState<KnowledgeEntityHit[]>([])
  const [showMatches, setShowMatches] = useState(false)
  const [query, setQuery] = useState("")
  const [searching, setSearching] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const gRef = useRef<SVGGElement>(null)
  const searchGeneration = useRef(0)
  const zoomRef = useRef<ZoomBehavior<SVGSVGElement, unknown> | null>(null)
  const options = useMemo(() => graph && graphOptions(graph), [graph])
  const view = useMemo(() => graph && projectGraph(graph, scope), [graph, scope])

  useEffect(() => () => {
    searchGeneration.current += 1
  }, [kbId])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError("")
    listKnowledgeFiles(kbId).then(items => {
      if (active) setFiles(new Map(items.map(file => [file.file_id, file.original_file_name])))
    }).catch(() => {
      // Graph evidence can still be opened by ID when document names are unavailable.
      if (active) setFiles(new Map())
    })
    getKnowledgeGraph(kbId)
      .then((result) => {
        if (active) setGraph(result)
      })
      .catch((caught: unknown) => {
        if (active)
          setError(
            caught instanceof Error ? caught.message : t("Request failed")
          )
      })
      .finally(() => {
        if (active) setLoading(false)
      })
    return () => {
      active = false
    }
  }, [kbId, t, reload])

  useEffect(() => {
    const container = containerRef.current
    if (!container || typeof ResizeObserver === "undefined") return
    const observer = new ResizeObserver((entries) => {
      const entry = entries[0]
      if (entry) {
        const { width, height } = entry.contentRect
        if (width > 0 && height > 0) setSize({ width, height })
      }
    })
    observer.observe(container)
    return () => observer.disconnect()
  }, [graph])

  useEffect(() => {
    const svg = svgRef.current
    const group = gRef.current
    if (!svg || !group) return
    const behavior = zoom<SVGSVGElement, unknown>()
      .extent([[-size.width / 2, -size.height / 2], [size.width / 2, size.height / 2]])
      .scaleExtent([0.05, 4])
      .on("zoom", (event) => {
        select(group).attr("transform", event.transform.toString())
      })
    zoomRef.current = behavior
    select(svg).call(behavior)
    return () => {
      zoomRef.current = null
      select(svg).on(".zoom", null)
    }
  }, [graph, size])

  const layout = useMemo(() => {
    const positions = new Map<string, { x: number; y: number }>()
    const nodes = graph?.nodes ?? []
    if (!nodes.length) return positions
    const positioned: PositionedNode[] = nodes.map((node) => ({ ...node }))
    const links = (graph?.edges ?? []).map((edge) => ({
      source: edge.source_entity_id,
      target: edge.target_entity_id,
    }))
    const simulation = forceSimulation(positioned)
      .force(
        "link",
        forceLink(links)
          .id((datum) => (datum as PositionedNode).entity_id)
          .distance(90)
      )
      .force("charge", forceManyBody().strength(-280))
      .force("center", forceCenter(0, 0))
      .force("collide", forceCollide(28))
      .stop()
    for (let tick = 0; tick < 300; tick += 1) simulation.tick()
    for (const node of positioned) {
      positions.set(node.entity_id, {
        x: node.x ?? 0,
        y: node.y ?? 0,
      })
    }
    return positions
  }, [graph])

  const adjacency = useMemo(() => {
    const map = new Map<string, Set<string>>()
    for (const edge of view?.edges ?? []) {
      const source = map.get(edge.source_entity_id) ?? new Set<string>()
      const target = map.get(edge.target_entity_id) ?? new Set<string>()
      source.add(edge.target_entity_id)
      target.add(edge.source_entity_id)
      map.set(edge.source_entity_id, source)
      map.set(edge.target_entity_id, target)
    }
    return map
  }, [view])

  const focus = useMemo(() => {
    if (!selectedId) return null
    const ids = new Set<string>([selectedId])
    let frontier = [selectedId]
    for (let step = 0; step < hops; step++) {
      const next: string[] = []
      for (const id of frontier) {
        for (const neighbor of adjacency.get(id) ?? []) {
          if (!ids.has(neighbor)) {
            ids.add(neighbor)
            next.push(neighbor)
          }
        }
      }
      frontier = next
    }
    return ids
  }, [selectedId, adjacency, hops])

  const nodesById = useMemo(() => new Map(view?.nodes.map(node => [node.entity_id, node])), [view])
  const selectedNode = selectedId ? nodesById.get(selectedId) : undefined
  const selectedRelation = view?.edges.find(edge => edge.relation_id === relationId)
  const connections = view?.edges.filter(edge => edge.source_entity_id === selectedId || edge.target_entity_id === selectedId) ?? []
  const matches = hits.filter(hit => nodesById.has(hit.entity_id))
  const matchedIds = new Set(matches.map(hit => hit.entity_id))

  function chooseNode(id: string | null, locate = false) {
    setRelationId(null)
    setSelectedId(id)
    setShowMatches(false)
    const point = id && layout.get(id)
    if (point && locate && zoomRef.current && svgRef.current) {
      select(svgRef.current).call(zoomRef.current.translateTo, point.x, point.y)
    }
  }

  function chooseRelation(id: string) {
    setSelectedId(null)
    setShowMatches(false)
    setRelationId(current => current === id ? null : id)
  }

  function zoomBy(factor: number) {
    if (svgRef.current && zoomRef.current) select(svgRef.current).call(zoomRef.current.scaleBy, factor)
  }

  function fitGraph() {
    const svg = svgRef.current
    const behavior = zoomRef.current
    if (!svg || !behavior || !view?.nodes.length) return
    const xs = view.nodes.map(node => layout.get(node.entity_id)?.x ?? 0)
    const ys = view.nodes.map(node => layout.get(node.entity_id)?.y ?? 0)
    const left = Math.min(...xs), right = Math.max(...xs)
    const top = Math.min(...ys), bottom = Math.max(...ys)
    const scale = Math.max(0.05, Math.min(1.6, size.width / (right - left + 180), size.height / (bottom - top + 120)))
    const transform = zoomIdentity.scale(scale).translate(-(left + right) / 2, -(top + bottom) / 2)
    select(svg).call(behavior.transform, transform)
  }

  function changeScope(next: GraphScope) {
    setScope(next)
    chooseNode(null)
  }

  async function handleSearch() {
    const text = query.trim()
    if (!text || searching) return
    const generation = ++searchGeneration.current
    setSearching(true)
    setSearchError("")
    try {
      const result = await searchKnowledgeEntities(kbId, text)
      if (generation !== searchGeneration.current) return
      setHits(result.hits)
      setShowMatches(true)
      setHasSearched(true)
    } catch (caught) {
      if (generation === searchGeneration.current) {
        setSearchError(caught instanceof Error ? caught.message : t("Request failed"))
      }
    } finally {
      if (generation === searchGeneration.current) setSearching(false)
    }
  }

  function labelVisible(node: { entity_id: string }): boolean {
    return (
      (view?.nodes.length ?? 0) <= 24 || focus?.has(node.entity_id) === true || matchedIds.has(node.entity_id)
    )
  }

  if (loading) {
    return (
      <div className="grid h-full place-items-center text-muted-foreground" role="status" aria-label={t("Loading knowledge graph")}>
        <Spinner className="size-6" />
      </div>
    )
  }
  if (error) {
    return (
      <div className="grid h-full place-content-center justify-items-center gap-4 text-sm text-muted-foreground"><p role="alert">{error}</p><Button variant="outline" onClick={() => setReload((value) => value + 1)}>{t("Retry")}</Button></div>
    )
  }
  if (!graph?.nodes.length || !view || !options) {
    return (
      <div className="grid h-full place-items-center">
        <Empty>
          <EmptyMedia className="mb-2 grid size-16 place-items-center rounded-2xl bg-selection text-selection-foreground"><Network className="size-7" strokeWidth={1.4} /></EmptyMedia>
          <EmptyTitle>{t("No entities yet")}</EmptyTitle>
          <EmptyDescription>{t("Index files and extract a graph to explore their connections.")}</EmptyDescription>
        </Empty>
      </div>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b px-4 py-2">
        <form
          role="search"
          className="flex w-60 items-center gap-1 rounded-lg border border-border bg-card p-0.5"
          onSubmit={(event) => {
            event.preventDefault()
            handleSearch()
          }}
        >
          <Input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder={t("Search entities")}
            aria-label={t("Search entities")}
            className="min-w-0 border-0 bg-transparent px-2 py-1"
          />
          {(query || hasSearched) && (
            <Button
              variant="ghost"
              type="button"
              size="sm"
              aria-label={t("Clear")}
              className="grid size-7 shrink-0 place-items-center rounded-md p-0 text-muted-foreground"
              onClick={() => {
                searchGeneration.current += 1
                setSearching(false)
                setHits([])
                setShowMatches(false)
                setQuery("")
                setHasSearched(false)
                setSearchError("")
              }}
            >
              <X size={14} />
            </Button>
          )}
          <Button
            variant="default"
            type="submit"
            aria-label={t("Search")}
            disabled={!query.trim() || searching}
            className="grid size-7 shrink-0 place-items-center rounded-md p-0"
          >
            {searching ? <Spinner className="size-3.5" /> : <Search size={14} />}
          </Button>
        </form>
        <GraphFilters options={options} scope={scope} files={files} onChange={changeScope} />
      </div>
      <div className="grid min-h-0 flex-1 grid-rows-[minmax(0,1fr)_auto] lg:grid-cols-[minmax(0,1fr)_auto] lg:grid-rows-1">
      <div ref={containerRef}
        className="relative min-h-0 min-w-0 overflow-hidden bg-background [background-image:radial-gradient(var(--border)_1px,transparent_1px)] [background-size:24px_24px]">
        {(searchError || hasSearched) && (
          <div
            className={`absolute left-4 top-3 z-10 max-h-[55%] max-w-64 overflow-y-auto rounded-md border border-border bg-card px-3 py-2 text-xs shadow-sm ${searchError ? "text-destructive" : "text-muted-foreground"}`}
            role={searchError ? "alert" : "status"}
          >
            {searchError || (matches.length > 0 ? (
              <>
                <Button size="sm" variant="ghost" className="w-full justify-between" aria-expanded={showMatches}
                  onClick={() => setShowMatches(value => !value)}>
                  {t("{{count}} matching entities", { count: matchedIds.size })}{showMatches ? <Minus /> : <Plus />}
                </Button>
                {showMatches && matches.map(hit => (
                  <Button key={hit.entity_id} variant="ghost" size="sm" className="mt-1 flex w-full min-w-0 justify-start"
                    aria-label={t("Locate {{name}}", { name: hit.name })} onClick={() => chooseNode(hit.entity_id, true)}>
                    <LocateFixed /><span className="truncate text-foreground">{hit.name}</span>
                    <span className="ml-auto tabular-nums">{formatScore(hit.similarity)}</span>
                  </Button>
                ))}
              </>
            ) : t("{{count}} matching entities", { count: 0 }))}
          </div>
        )}
        {!view.nodes.length && (
          <div className="absolute inset-0 grid place-content-center justify-items-center gap-2 text-xs text-muted-foreground">
            <p>{t("No entities match these filters.")}</p>
            <Button variant="outline" size="sm" onClick={() => changeScope(allGraph)}>{t("Reset graph")}</Button>
          </div>
        )}
        <div className="absolute right-4 bottom-4 left-4 z-10 flex flex-wrap items-center justify-between gap-2">
          <div className="flex gap-3 rounded-md border bg-card px-3 py-2 text-[11px] text-muted-foreground shadow-sm">
            <span>{t("{{count}} entities", { count: view.nodes.length })}</span>
            <span>{t("{{count}} relations", { count: view.edges.length })}</span>
          </div>
          <div className="flex items-center gap-1 rounded-md border bg-card p-1 shadow-sm">
            <Button size="icon-xs" variant="ghost" aria-label={t("Zoom out")} title={t("Zoom out")} onClick={() => zoomBy(0.8)}><Minus /></Button>
            <Button size="icon-xs" variant="ghost" aria-label={t("Zoom in")} title={t("Zoom in")} onClick={() => zoomBy(1.25)}><Plus /></Button>
            <Button size="icon-xs" variant="ghost" aria-label={t("Fit graph")} title={t("Fit graph")} onClick={fitGraph}><Maximize /></Button>
          </div>
        </div>
        <svg
          ref={svgRef}
          width="100%"
          height="100%"
          viewBox={`${-size.width / 2} ${-size.height / 2} ${size.width} ${size.height}`}
          className="cursor-grab active:cursor-grabbing"
          onClick={() => chooseNode(null)}
        >
          <g ref={gRef}>
            {view.edges.map((edge) => {
              const source = layout.get(edge.source_entity_id)
              const target = layout.get(edge.target_entity_id)
              if (!source || !target) return null
              const selected = relationId === edge.relation_id
              const highlighted = selected || (focus?.has(edge.source_entity_id) && focus.has(edge.target_entity_id))
              const label = `${nodesById.get(edge.source_entity_id)?.name} → ${edge.type} → ${nodesById.get(edge.target_entity_id)?.name}`
              const points = { x1: source.x, y1: source.y, x2: target.x, y2: target.y }
              return (
                <g key={edge.relation_id} role="button" tabIndex={0} aria-label={label} aria-pressed={selected}
                  className="group cursor-pointer outline-none"
                  onKeyDown={event => {
                    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); chooseRelation(edge.relation_id) }
                  }}
                  onClick={event => { event.stopPropagation(); chooseRelation(edge.relation_id) }}>
                  <title>{label}</title>
                  <line {...points} stroke="transparent" strokeWidth={14} />
                  <line {...points} className={highlighted ? "stroke-primary" : "stroke-muted-foreground/50 group-hover:stroke-primary group-focus-visible:stroke-primary"}
                    strokeWidth={selected ? 3 : highlighted ? 1.5 : 1} />
                  {selected && <text x={(source.x + target.x) / 2} y={(source.y + target.y) / 2 - 6}
                    textAnchor="middle" className="fill-primary stroke-background text-[11px]" strokeWidth={4} paintOrder="stroke">{edge.type}</text>}
                </g>
              )
            })}
            {view.nodes.map((node) => {
              const position = layout.get(node.entity_id)
              if (!position) return null
              const dimmed =
                focus !== null && !focus.has(node.entity_id)
              const matched = matchedIds.has(node.entity_id)
              return (
                <g
                  key={node.entity_id}
                  className="group cursor-pointer outline-none focus-visible:outline-2 focus-visible:outline-ring focus-visible:outline-offset-4"
                  role="button"
                  tabIndex={0}
                  aria-label={node.name}
                  aria-pressed={node.entity_id === selectedId}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); chooseNode(node.entity_id === selectedId ? null : node.entity_id) }
                  }}
                  style={{ opacity: dimmed ? 0.15 : 1 }}
                  onClick={(event) => {
                    event.stopPropagation()
                    chooseNode(
                      node.entity_id === selectedId ? null : node.entity_id
                    )
                  }}
                >
                  <title>{node.name}</title>
                  <circle
                    cx={position.x}
                    cy={position.y}
                    r={10}
                    style={{ fill: options.colors.get(node.type) }}
                    className="group-focus-visible:stroke-foreground group-focus-visible:stroke-[3]"
                  />
                  {(matched || node.entity_id === selectedId || selectedRelation?.source_entity_id === node.entity_id || selectedRelation?.target_entity_id === node.entity_id) && (
                    <circle
                      cx={position.x}
                      cy={position.y}
                      r={14}
                      className="fill-none stroke-primary"
                      strokeWidth={2}
                    />
                  )}
                  {labelVisible(node) && (
                    <text
                      x={position.x + 15}
                      y={position.y + 4}
                      className="fill-foreground stroke-background text-[11px]"
                      strokeWidth={4}
                      paintOrder="stroke"
                    >
                      {node.name}
                    </text>
                  )}
                </g>
              )
            })}
          </g>
        </svg>
      </div>

      {selectedRelation && (
        <aside aria-label={t("Relation details")} className="max-h-60 overflow-y-auto border-t p-4 text-sm lg:max-h-none lg:w-72 lg:border-t-0 lg:border-l">
          <div className="flex items-center justify-between gap-2">
            <h2 className="break-words text-base font-semibold">{t("Relation details")}</h2>
            <Button size="icon-xs" variant="ghost" aria-label={t("Close")} onClick={() => chooseNode(null)}><X /></Button>
          </div>
          <div className="mt-4 grid gap-2">
            {[selectedRelation.source_entity_id, selectedRelation.target_entity_id].map((id, index) => (
              <div key={index} className="grid gap-1">
                {index === 1 && <p className="border-l-2 border-primary py-1 pl-3 text-xs text-primary">{selectedRelation.type} ↓</p>}
                <Button variant="outline" className="h-auto justify-start whitespace-normal break-all text-left" onClick={() => chooseNode(id, true)}>
                  <LocateFixed />{nodesById.get(id)?.name}
                </Button>
              </div>
            ))}
          </div>
          {selectedRelation.file_id && (
            <div className="mt-4 grid gap-1 border-t pt-3 text-xs text-muted-foreground">
              <span className="truncate">{files.get(selectedRelation.file_id) ?? selectedRelation.file_id}</span>
              <SourceButton kbId={kbId} fileId={selectedRelation.file_id} source={selectedRelation.source} label={t("Relation source")} />
            </div>
          )}
        </aside>
      )}
      {selectedNode && (
        <aside aria-label={t("Entity details")} className="max-h-60 overflow-y-auto border-t p-4 text-sm lg:max-h-none lg:w-72 lg:border-t-0 lg:border-l">
          <div className="flex items-start justify-between gap-2">
            <h2 className="min-w-0 break-words text-base font-semibold">
              {selectedNode.name}
            </h2>
            <Button
              variant="ghost"
              type="button"
              aria-label={t("Close")}
              className="grid size-7 shrink-0 place-items-center rounded-md p-0 text-muted-foreground"
              onClick={() => chooseNode(null)}
            >
              <X size={14} />
            </Button>
          </div>
          {selectedNode.type && (
            <Badge variant="outline" className="mt-2">
              {selectedNode.type}
            </Badge>
          )}
          {selectedNode.description && (
            <p className="mt-3 whitespace-pre-wrap text-muted-foreground">
              {selectedNode.description}
            </p>
          )}
          <div className="mt-4 grid gap-2 border-t border-border pt-3 text-xs text-muted-foreground">
            {selectedNode.file_id && <span className="truncate">{files.get(selectedNode.file_id) ?? selectedNode.file_id}</span>}
            {selectedNode.file_id && <SourceButton kbId={kbId} fileId={selectedNode.file_id} source={selectedNode.source} label={t("Source file")} />}
            <div className="my-2 flex items-center gap-1">
              <span className="mr-auto">{t("Highlight depth")}</span>
              {[1, 2, 3].map(n => <Button key={n} size="sm" aria-pressed={n === hops} variant={n === hops ? "secondary" : "ghost"} onClick={() => setHops(n)}>{t("{{count}}-hop", { count: n })}</Button>)}
            </div>
            <p className="font-medium text-foreground">{t("Relations")} · {connections.length}</p>
            {connections.map(edge => {
              const outgoing = edge.source_entity_id === selectedId
              const peer = nodesById.get(outgoing ? edge.target_entity_id : edge.source_entity_id)
              return <div key={edge.relation_id} className="grid gap-1 border-t py-2">
                <Button variant="link" size="sm" className="justify-start" onClick={() => chooseRelation(edge.relation_id)}>
                  {outgoing ? "→" : "←"} {edge.type}
                </Button>
                {peer && <Button variant="ghost" size="sm" className="h-auto justify-start whitespace-normal break-all text-foreground" onClick={() => chooseNode(peer.entity_id, true)}>{peer.name}</Button>}
                {edge.file_id && <SourceButton kbId={kbId} fileId={edge.file_id} source={edge.source} label={t("Relation source")} />}
              </div>
            })}
          </div>
        </aside>
      )}
      </div>
    </div>
  )
}
