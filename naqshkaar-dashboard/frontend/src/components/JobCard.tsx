// One job: how it stands, its log and the memory it needed, and what can be done with it.
import { ActionIcon, Anchor, Badge, Button, Card, Collapse, Group, Progress, Stack, Table, Text, Tooltip } from "@mantine/core";
import { modals } from "@mantine/modals";
import { notifications } from "@mantine/notifications";
import { IconArrowBarToUp, IconBan, IconChevronDown, IconChevronUp, IconRepeat, IconTrash } from "../icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { absoluteTime, duration, isActiveJob, relativeTime } from "../format";
import type { Job, Made } from "../types";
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
    queryClient.invalidateQueries({ queryKey: ["tasks"] });
    queryClient.invalidateQueries({ queryKey: ["home"] });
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
    onSuccess: (made: Made) => {
      notifications.show({ color: "teal", message: made.message ?? "In the queue again" });
      refresh();
    },
    onError: (e) => notifications.show({ color: "red", title: "Could not run again", message: (e as Error).message }),
  });
  const first = useMutation({
    mutationFn: () => api.jobFirst(job.id),
    onSuccess: () => { notifications.show({ color: "teal", message: "The next free worker takes it" }); refresh(); },
    onError: (e) => notifications.show({ color: "red", message: (e as Error).message }),
  });
  const remove = useMutation({
    mutationFn: () => api.toBin("job", job.id),
    onSuccess: () => { notifications.show({ color: "gray", message: "In the bin for 30 days" }); refresh(); },
    onError: (e) => notifications.show({ color: "red", message: (e as Error).message }),
  });
  const stages = (detail.data?.runtime_meta?.stages ?? []) as { stage: string; seconds: number; peak_vram_gb?: number; peak_ram_gb?: number }[];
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
            {showProduct && <Anchor component={Link} to={`/products/${job.product_id}`} size="sm" fw={500} truncate>{job.product_title ?? `Product ${job.product_id}`}</Anchor>}
          </Group>
          <Group gap={4} wrap="nowrap">
            {job.status === "queued" && (
              <Tooltip label="Make this one next">
                <ActionIcon variant="subtle" onClick={() => first.mutate()} loading={first.isPending} aria-label="Make this one next"><IconArrowBarToUp size={16} /></ActionIcon>
              </Tooltip>
            )}
            {active && (
              <Tooltip label="Cancel">
                <ActionIcon variant="subtle" color="red" onClick={confirmCancel} loading={cancel.isPending} aria-label="Cancel job">
                  <IconBan size={16} />
                </ActionIcon>
              </Tooltip>
            )}
            {!active && (
              <Tooltip label={job.from_a_raw_photo ? "Try again: the background is removed first" : "Try again with the same pictures and settings"}>
                <ActionIcon variant="subtle" onClick={() => retry.mutate()} loading={retry.isPending} aria-label="Try again">
                  <IconRepeat size={16} />
                </ActionIcon>
              </Tooltip>
            )}
            {!active && (
              <Tooltip label="Delete">
                <ActionIcon variant="subtle" color="gray" onClick={() => remove.mutate()} loading={remove.isPending} aria-label="Delete job"><IconTrash size={16} /></ActionIcon>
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
          {job.finished_at && (job.started_at ?? job.claimed_at) && job.status === "succeeded" && ` · took ${duration((new Date(job.finished_at).getTime() - new Date((job.started_at ?? job.claimed_at)!).getTime()) / 1000)}`}
        </Text>
        {job.error_message && (!active || job.attempts > 0) && <Text size="xs" c={active ? "orange" : "red"} style={{ overflowWrap: "anywhere" }}>{active && "Last time: "}{job.error_message}</Text>}
        <Button
          variant="subtle" size="compact-xs" color="gray" w="fit-content"
          onClick={() => setShowLog((v) => !v)}
          rightSection={showLog ? <IconChevronUp size={14} /> : <IconChevronDown size={14} />}
          aria-expanded={showLog}
        >
          {showLog ? "Hide" : "Log and memory"}
        </Button>
        <Collapse in={showLog}>
          {stages.length > 0 && (
            <Table fz="xs" mb="xs" aria-label="Memory and time of each step">
              <Table.Thead><Table.Tr><Table.Th>Step</Table.Th><Table.Th>Time</Table.Th><Table.Th>Graphics memory</Table.Th><Table.Th>Main memory</Table.Th></Table.Tr></Table.Thead>
              <Table.Tbody>{stages.map((x, i) => <Table.Tr key={i}><Table.Td>{x.stage}</Table.Td><Table.Td>{duration(x.seconds)}</Table.Td><Table.Td>{x.peak_vram_gb ?? "—"} GB</Table.Td><Table.Td>{x.peak_ram_gb ?? "—"} GB</Table.Td></Table.Tr>)}</Table.Tbody>
            </Table>
          )}
          <Text component="pre" className="log" m={0} p="xs" bg="var(--mantine-color-default-hover)" style={{ borderRadius: 6 }}>
            {detail.data?.log ?? (detail.isPending ? "Loading…" : "")}
          </Text>
        </Collapse>
      </Stack>
    </Card>
  );
}
