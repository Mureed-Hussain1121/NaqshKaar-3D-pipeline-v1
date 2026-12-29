// Two things every page needs: doing something and saying how it went, and following the dashboard's own long work.
import { notifications } from "@mantine/notifications";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { api } from "./api";
import type { Task } from "./types";

export const isActive = (t: Task) => t.status === "queued" || t.status === "running";

export function useRefresh() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ predicate: (q) => q.queryKey[0] !== "session" });
}

/** One button's work: `act.mutate({ run, done })`. Success and failure are both said, and every page is fresh afterwards. */
export function useAct() {
  const refresh = useRefresh();
  return useMutation({
    mutationFn: ({ run }: { run: () => Promise<unknown>; done?: string; then?: (result: never) => void }) => run(),
    onSuccess: (result, { done, then }) => {
      if (done) notifications.show({ color: "teal", message: done, autoClose: 3000 });
      then?.(result as never);
      refresh();
    },
    onError: (e) => {
      notifications.show({ color: "red", title: "Not done", message: (e as Error).message, autoClose: 8000 });
      refresh();
    },
  });
}

/** The dashboard's tasks. When one ends, its result is said once, and the pages are fresh. */
export function useTasks() {
  const refresh = useRefresh();
  const running = useRef<Set<number>>(new Set());
  const tasks = useQuery({
    queryKey: ["tasks"],
    queryFn: api.tasks,
    refetchInterval: (q) => (q.state.data?.items.some(isActive) ? 2_000 : 15_000),
  });
  useEffect(() => {
    const items = tasks.data?.items ?? [];
    const ended = items.filter((t) => running.current.has(t.id) && !isActive(t));
    running.current = new Set(items.filter(isActive).map((t) => t.id));
    for (const t of ended) {
      notifications.show({
        color: t.status === "done" ? (t.problems.length ? "yellow" : "teal") : t.status === "cancelled" ? "gray" : "red",
        title: t.title, message: t.error ?? t.message ?? t.status, autoClose: t.status === "done" ? 5000 : 12000,
      });
    }
    if (ended.length) refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasks.data]);
  return tasks.data?.items ?? [];
}
