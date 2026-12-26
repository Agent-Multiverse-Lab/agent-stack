import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router";

import { getCooperationTree } from "@/api/cooperation";
import { useCooperation } from "./useCooperation";

const parameter = "session_id";
const unavailable = "Session is unavailable";

/** 根会话是页面入口，查询参数选中协作标签。选中根标识表示展开会话树。 */
export function useSessionNavigation(currentId: string, active: boolean) {
  const navigate = useNavigate();
  const location = useLocation();
  const target = currentId ? new URLSearchParams(location.search).get(parameter) : null;
  const resolving = useRef<AbortController | null>(null);
  const [error, setError] = useState("");

  const cancel = useCallback(() => {
    resolving.current?.abort();
    resolving.current = null;
  }, []);
  useLayoutEffect(() => cancel, [cancel, location.key, currentId]);
  useEffect(() => setError(""), [currentId]);

  const go = useCallback((root: string, tab: string | null, replace = false) => {
    cancel();
    setError("");
    if (!root || (root === currentId && tab === target)) return;
    const samePage = root === currentId;
    const params = new URLSearchParams(samePage ? location.search : "");
    if (tab) params.set(parameter, tab);
    else params.delete(parameter);
    void navigate({
      pathname: `/c/${encodeURIComponent(root)}`,
      search: params.toString(),
      hash: samePage ? location.hash : "",
    }, { replace, state: samePage ? location.state : null });
  }, [cancel, currentId, target, location, navigate]);

  // 工具中可能引用其他树或刚创建、尚未轮询到的会话。只有最后一次点击可以改变路由。
  const navigateToSession = useCallback(async (id: string) => {
    cancel();
    if (!currentId || !id) return;
    const controller = new AbortController();
    resolving.current = controller;
    setError("");
    try {
      const { root_thread_id: root, sessions } = await getCooperationTree(id, controller.signal);
      if (controller.signal.aborted) return;
      if (!root || !sessions.some((s) => s.thread_id === id) || !sessions.some((s) => s.thread_id === root)) {
        setError(unavailable);
        return;
      }
      go(root, id === root ? null : id);
    } catch (cause) {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : unavailable);
    } finally {
      if (resolving.current === controller) resolving.current = null;
    }
  }, [cancel, currentId, go]);

  const tree = useCooperation(currentId, active, {
    target, select: (id) => go(currentId, id), navigateToSession,
  });

  const isChild = tree.sessions.some((session) => session.thread_id === currentId && session.parent_thread_id);
  useEffect(() => {
    // 慢到的路由恢复不能盖过已开始的新点击。
    if (!tree.rootId || resolving.current) return;
    if (tree.rootId !== currentId && isChild) {
      // 兼容直接打开 /c/<子会话>。替换旧地址，返回时不再触发相同跳转。
      go(tree.rootId, currentId, true);
    } else if (tree.missingTarget) {
      go(currentId, null, true);
      setError(unavailable);
    }
  }, [currentId, tree.rootId, tree.missingTarget, isChild, go]);

  const reload = tree.refresh;
  const refresh = useCallback(() => {
    setError("");
    reload();
  }, [reload]);
  return { ...tree, error: error || tree.error, refresh };
}
