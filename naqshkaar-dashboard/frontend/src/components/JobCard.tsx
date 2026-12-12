import {
  ActionIcon, Badge, Button, Card, Collapse, Group, Progress, Stack, Text, Tooltip,
} from "@mantine/core";
import { modals } from "@mantine/modals";
import { notifications } from "@mantine/notifications";
import { IconBan, IconChevronDown, IconChevronUp, IconRepeat } from "../icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../api";
import { absoluteTime, isActiveJob, relativeTime } from "../format";
import type { Job } from "../types";
import { JobStatusBadge } from "./Badges";

export default function JobCard({ job, showProduct = false }: { job: Job; showProduct?: boolean }) {
  const queryClient = useQueryClient();
  const [showLog, setShowLog] = useState(false);
  const active = isActiveJob(job.status);
  const detail = useQuery({
    queryKey: ["job", job.id],
    queryFn: () => api.job(job.id),
    enabled: showLog,
    refetchInterval: showLog && active ? 2_000 : false,
  });
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["product"] });
    queryClient.invalidateQueries({ queryKey: ["products"] });
    queryClient.invalidateQueries({ queryKey: ["jobs"] });
    queryClient.invalidateQueries({ queryKey: ["stats"] });
  };
  const cancel = useMutation({
    mutationFn: () => api.cancelJob(job.id),
    onSuccess: () => {
      notifications.show({ color: "gray", message: "Job cancelled" });
      refresh();
    },
    onError: (e) => notifications.show({ color: "red", title: "Could not cancel", message: (e as Error).message }),
  });
  const retry = useMutation({
    mutationFn: () => api.retryJob(job.id),
    onSuccess: () => {
      notifications.show({ color: "teal", message: "Queued again with the same pictures" });
      refresh();
    },
    onError: (e) => notifications.show({ color: "red", title: "Could not run again", message: (e as Error).message }),
  });
  const confirmCancel = () =>
    modals.openConfirmModal({
      title: "Cancel this job?",
      children: <Text size="sm">If a worker is running it, it stops at its next step. The pictures are kept, so you can run it again.</Text>,
      labels: { confirm: "Cancel job", cancel: "Keep it" },
      confirmProps: { color: "red" },
      onConfirm: () => cancel.mutate(),
    });

  return (
    <Card withBorder padding="sm" radius="md">
      <Stack gap={6}>
        <Group justify="space-between" wrap="nowrap" gap="xs">
          <Group gap={8} wrap="nowrap" style={{ minWidth: 0 }}>
            <JobStatusBadge status={job.status} />
            <Badge variant="outline" color="gray">{job.engine}</Badge>
            {showProduct && <Text size="sm" fw={500} truncate>{job.product_title ?? `Product ${job.product_id}`}</Text>}
          </Group>
          <Group gap={4} wrap="nowrap">
            {active && (
              <Tooltip label="Cancel">
                <ActionIcon variant="subtle" color="red" onClick={confirmCancel} loading={cancel.isPending} aria-label="Cancel job">
                  <IconBan size={16} />
                </ActionIcon>
              </Tooltip>
            )}
            {!active && (
              <Tooltip label="Run again with the same pictures and engine">
                <ActionIcon variant="subtle" onClick={() => retry.mutate()} loading={retry.isPending} aria-label="Run again">
                  <IconRepeat size={16} />
                </ActionIcon>
              </Tooltip>
            )}
          </Group>
        </Group>
        {active && (
          <Progress
            value={job.status === "queued" ? 100 : Math.max(job.progress, 3)}
            striped
            animated
            color={job.status === "queued" ? "gray" : undefined}
            aria-label={job.status === "queued" ? "Waiting for a worker" : `${Math.round(job.progress)}% done`}
          />
        )}
        <Text size="xs" c="dimmed">
          <Tooltip label={absoluteTime(job.created_at)}><span>Created {relativeTime(job.created_at)}</span></Tooltip>
          {" · "}attempt {job.attempts}/{job.max_attempts}
          {job.worker_id && ` · ${job.worker_id}`}
          {" · "}{job.inputs.length} picture{job.inputs.length === 1 ? "" : "s"}
          {job.status === "running" && ` · ${Math.round(job.progress)}%`}
        </Text>
        {job.error_message && <Text size="xs" c="red">{job.error_message}</Text>}
        <Button
          variant="subtle" size="compact-xs" color="gray" w="fit-content"
          onClick={() => setShowLog((v) => !v)}
          rightSection={showLog ? <IconChevronUp size={14} /> : <IconChevronDown size={14} />}
          aria-expanded={showLog}
        >
          {showLog ? "Hide log" : "Show log"}
        </Button>
        <Collapse in={showLog}>
          <Text component="pre" className="log" m={0} p="xs" bg="var(--mantine-color-default-hover)" style={{ borderRadius: 6 }}>
            {detail.data?.log ?? (detail.isPending ? "Loading…" : "")}
          </Text>
        </Collapse>
      </Stack>
    </Card>
  );
}
