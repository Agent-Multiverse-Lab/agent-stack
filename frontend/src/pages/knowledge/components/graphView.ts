import type { KnowledgeGraphResponse } from "@/api/knowledge"

export interface GraphScope {
  fileId: string | null
  entityType: string | null
  relationType: string | null
}

export const allGraph: GraphScope = { fileId: null, entityType: null, relationType: null }

function typeCounts(items: { type: string }[]) {
  const counts = new Map<string, number>()
  for (const item of items) counts.set(item.type, (counts.get(item.type) ?? 0) + 1)
  return Array.from(counts, ([name, count]) => ({ name, count }))
    .sort((a, b) => b.count - a.count || a.name.localeCompare(b.name))
}

export function graphOptions(graph: KnowledgeGraphResponse) {
  const ids = new Set<string>()
  for (const node of graph.nodes) if (node.file_id) ids.add(node.file_id)
  for (const edge of graph.edges) if (edge.file_id) ids.add(edge.file_id)
  const entityTypes = typeCounts(graph.nodes)
  const colors = new Map(entityTypes.map(({ name }, index) => [name, `var(--chart-${index % 5 + 1})`]))
  return { files: Array.from(ids), entityTypes, relationTypes: typeCounts(graph.edges), colors }
}

export function projectGraph(graph: KnowledgeGraphResponse, scope: GraphScope) {
  // An entity can be shared by several documents. Keep both endpoints of a
  // document's own relations, without pulling in relations from other documents.
  const { fileId, entityType, relationType } = scope
  const typed = new Set(graph.nodes.filter(node => entityType === null || node.type === entityType).map(node => node.entity_id))
  const edges = graph.edges.filter(edge =>
    (fileId === null || edge.file_id === fileId) &&
    (relationType === null || edge.type === relationType) &&
    typed.has(edge.source_entity_id) && typed.has(edge.target_entity_id)
  )
  const endpoints = new Set(edges.flatMap(edge => [edge.source_entity_id, edge.target_entity_id]))
  const nodes = graph.nodes.filter(node => endpoints.has(node.entity_id) ||
    (relationType === null && (fileId === null || node.file_id === fileId) && typed.has(node.entity_id)))
  return { nodes, edges }
}
