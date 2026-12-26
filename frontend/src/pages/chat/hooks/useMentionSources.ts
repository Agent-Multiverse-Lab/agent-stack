import { useEffect, useEffectEvent, useState } from "react";
import { listKnowledgeBases } from "@/api/knowledge";
import { listMentionMcps, searchMentionSessions } from "@/api/mention-resources";
import { searchMentionFiles } from "@/api/mention-search";
import { listAccessibleSkills } from "@/api/skill";
import { listChatAgents } from "@/api/thread";
import { useTranslation } from "@/i18n";
import type { MentionItem, MentionSources } from "@/pages/chat/mentions";

type Result = { key: string; items: MentionItem[]; failed: boolean };

// 每个来源独立响应，慢查询或单个服务出错不会阻塞其他候选。
function useCandidates(
  provided: MentionItem[] | undefined,
  key: string | null,
  load: (signal: AbortSignal) => Promise<MentionItem[]>,
  delay = 0,
) {
  const [result, setResult] = useState<Result | null>(null);
  const fetchItems = useEffectEvent(load);
  const remoteKey = provided ? null : key;
  useEffect(() => {
    setResult(null);
    if (remoteKey === null) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timer = window.setTimeout(async () => {
      try {
        const items = await fetchItems(signal);
        if (!signal.aborted) setResult({ key: remoteKey, items, failed: false });
      } catch {
        if (!signal.aborted) setResult({ key: remoteKey, items: [], failed: true });
      }
    }, delay);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [remoteKey, delay]);

  const current = result?.key === remoteKey ? result : null;
  return {
    items: provided ?? current?.items ?? [],
    pending: remoteKey !== null && !current,
    failed: current?.failed ?? false,
  };
}

export function useMentionSources(
  query: string | null,
  agentId?: string,
  threadId?: string,
  provided?: MentionSources,
  projectId?: string,
) {
  const { t, i18n } = useTranslation();
  const open = query !== null;
  const searchKey = open ? JSON.stringify([threadId, projectId, query]) : null;
  const catalogKey = open ? "catalog" : null;
  const agentKey = open && agentId ? JSON.stringify([agentId, threadId]) : null;

  const files = useCandidates(provided?.files, searchKey, async (signal) => {
    const entries = await searchMentionFiles(query ?? "", threadId, signal, projectId);
    return entries.map((entry) => ({
      type: "file", value: entry.path, label: entry.name,
      description: entry.path, isDir: entry.is_dir,
    }));
  }, 250);
  const sessions = useCandidates(provided?.sessions, searchKey, async (signal) => {
    const matches = await searchMentionSessions(query ?? "", signal);
    return matches.filter((session) => session.thread_id !== threadId).slice(0, 5)
      .map((session) => ({
        type: "session", value: session.thread_id, label: session.title?.trim() || t("Untitled Session"),
        description: session.updated_at
          ? new Date(session.updated_at).toLocaleDateString(i18n.language)
          : undefined,
      }));
  }, 250);
  const knowledge = useCandidates(provided?.knowledgeBases, catalogKey, async () =>
    (await listKnowledgeBases()).map((base) => ({
      type: "knowledge", value: base.name, label: base.name, description: base.description ?? "",
    })),
  );
  const agents = useCandidates(provided?.agents, catalogKey, async () =>
    (await listChatAgents()).map((agent) => ({
      type: "agent", value: agent.id, label: agent.name || agent.id, description: agent.description,
    })),
  );
  const skills = useCandidates(provided?.skills, agentKey, async (signal) =>
    (await listAccessibleSkills(agentId!, signal)).map((skill) => ({
      type: "skill", value: skill.slug, label: skill.name, description: skill.description,
    })),
  );
  const mcps = useCandidates(provided?.mcps, agentKey, async (signal) =>
    (await listMentionMcps(agentId!, threadId, signal)).map((name) => ({
      type: "mcp", value: name, label: name,
    })),
  );
  const sources = [files, sessions, knowledge, agents, skills, mcps];
  return {
    files: files.items, sessions: sessions.items, knowledgeBases: knowledge.items,
    agents: agents.items, skills: skills.items, mcps: mcps.items,
    pending: sources.some((source) => source.pending),
    failed: sources.some((source) => source.failed),
  };
}
