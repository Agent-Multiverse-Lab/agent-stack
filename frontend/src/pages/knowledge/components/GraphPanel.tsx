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
import { zoom } from "d3-zoom"
import { Network, Search, X } from "lucide-react"
import { SourceButton } from "@/components/common/DocumentReader"
import { getKnowledgeGraph, searchKnowledgeEntities } from "@/api/knowledge"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyMedia, EmptyTitle } from "@/components/ui/empty"
import { Input } from "@/components/ui/input"
import { Spinner } from "@/components/ui/spinner"
import { useTranslation } from "@/i18n"
import type { KnowledgeGraphResponse } from "@/api/knowledge"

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
  const [matchedIds, setMatchedIds] = useState<Set<string>>(new Set())
  const [query, setQuery] = useState("")
  const [searching, setSearching] = useState(false)
  const containerRef = useRef<HTMLDivElement>(null)
  const svgRef = useRef<SVGSVGElement>(null)
  const gRef = useRef<SVGGElement>(null)
  const searchGeneration = useRef(0)

  useEffect(() => () => {
    searchGeneration.current += 1
  }, [kbId])

  useEffect(() => {
    let active = true
    setLoading(true)
    setError("")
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
      .scaleExtent([0.25, 4])
      .on("zoom", (event) => {
        select(group).attr("transform", event.transform.toString())
      })
    select(svg).call(behavior)
    return () => {
      select(svg).on(".zoom", null)
    }
  }, [graph])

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
    for (const edge of graph?.edges ?? []) {
      const source = map.get(edge.source_entity_id) ?? new Set<string>()
      const target = map.get(edge.target_entity_id) ?? new Set<string>()
      source.add(edge.target_entity_id)
      target.add(edge.source_entity_id)
      map.set(edge.source_entity_id, source)
      map.set(edge.target_entity_id, target)
    }
    return map
  }, [graph])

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

  const selectedNode = graph?.nodes.find(
    (node) => node.entity_id === selectedId
  )

  const nodesById = useMemo(() => new Map(graph?.nodes.map(node => [node.entity_id, node])), [graph])
  const connections = graph?.edges.filter(edge => edge.source_entity_id === selectedId || edge.target_entity_id === selectedId) ?? []

  async function handleSearch() {
    const text = query.trim()
    if (!text || searching) return
    const generation = ++searchGeneration.current
    setSearching(true)
    setSearchError("")
    try {
      const result = await searchKnowledgeEntities(kbId, text)
      if (generation !== searchGeneration.current) return
      setMatchedIds(new Set(result.hits.map((hit) => hit.entity_id)))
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
      (graph?.nodes.length ?? 0) <= 24 || focus?.has(node.entity_id) === true || matchedIds.has(node.entity_id)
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
  if (!graph?.nodes.length) {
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
    <div className="grid h-full min-h-0 [grid-template-columns:minmax(0,1fr)_auto]">
      <div
        ref={containerRef}
        className="relative min-h-0 min-w-0 overflow-hidden bg-background [background-image:radial-gradient(var(--border)_1px,transparent_1px)] [background-size:24px_24px]"
      >
        <form
          role="search"
          className="absolute left-6 top-6 z-10 flex w-64 items-center gap-1 rounded-lg border border-border bg-card p-1 shadow-sm"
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
                setMatchedIds(new Set())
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

        {(searchError || hasSearched) && (
          <div
            className={`absolute left-6 top-19 z-10 max-w-64 rounded-md border border-border bg-card px-3 py-2 text-xs shadow-sm ${searchError ? "text-destructive" : "text-muted-foreground"}`}
            role={searchError ? "alert" : "status"}
          >
            {searchError || t("{{count}} matching entities", { count: matchedIds.size })}
          </div>
        )}
        <div className="absolute bottom-5 left-6 z-10 flex gap-4 rounded-md border border-border bg-card px-3 py-2 text-[11px] text-muted-foreground shadow-sm"><span>{t("{{count}} entities", { count: graph.entity_count })}</span><span>{t("{{count}} relations", { count: graph.relation_count })}</span></div>
        <svg
          ref={svgRef}
          width="100%"
          height="100%"
          viewBox={`${-size.width / 2} ${-size.height / 2} ${size.width} ${size.height}`}
          className="cursor-grab active:cursor-grabbing"
          onClick={() => setSelectedId(null)}
        >
          <g ref={gRef}>
            {graph.edges.map((edge) => {
              const source = layout.get(edge.source_entity_id)
              const target = layout.get(edge.target_entity_id)
              if (!source || !target) return null
              const highlighted =
                focus?.has(edge.source_entity_id) === true &&
                focus?.has(edge.target_entity_id) === true
              return (
                <line
                  key={edge.relation_id}
                  x1={source.x}
                  y1={source.y}
                  x2={target.x}
                  y2={target.y}
                  className={
                    highlighted ? "stroke-primary" : "stroke-border"
                  }
                  strokeWidth={highlighted ? 1.5 : 1}
                />
              )
            })}
            {graph.nodes.map((node) => {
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
                    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setSelectedId(node.entity_id === selectedId ? null : node.entity_id) }
                  }}
                  style={{ opacity: dimmed ? 0.15 : 1 }}
                  onClick={(event) => {
                    event.stopPropagation()
                    setSelectedId(
                      node.entity_id === selectedId ? null : node.entity_id
                    )
                  }}
                >
                  <title>{node.name}</title>
                  <circle
                    cx={position.x}
                    cy={position.y}
                    r={10}
                    className={`${
                      matched || node.entity_id === selectedId
                        ? "fill-primary"
                        : "fill-muted-foreground"
                    } group-focus-visible:stroke-foreground group-focus-visible:stroke-[3]`}
                  />
                  {matched && (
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

      {selectedNode && (
        <aside className="w-72 overflow-y-auto border-l border-border p-4 text-sm">
          <div className="flex items-start justify-between gap-2">
            <h2 className="min-w-0 break-words text-base font-semibold">
              {selectedNode.name}
            </h2>
            <Button
              variant="ghost"
              type="button"
              aria-label={t("Close")}
              className="grid size-7 shrink-0 place-items-center rounded-md p-0 text-muted-foreground"
              onClick={() => setSelectedId(null)}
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
                <span>{outgoing ? "→" : "←"} {edge.type}</span>
                {peer && <Button variant="ghost" size="sm" className="h-auto justify-start whitespace-normal break-all text-foreground" onClick={() => setSelectedId(peer.entity_id)}>{peer.name}</Button>}
                {edge.file_id && <SourceButton kbId={kbId} fileId={edge.file_id} source={edge.source} label={t("Relation source")} />}
              </div>
            })}
          </div>
        </aside>
      )}
    </div>
  )
}
