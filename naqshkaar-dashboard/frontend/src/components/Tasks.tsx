// The dashboard's own long work (pictures, cut-outs, publishing, prices): always one click away, with cancel and try again.
import { ActionIcon, Badge, Button, Group, Popover, Progress, ScrollArea, Stack, Text, Tooltip } from "@mantine/core";

import { api } from "../api";
import { relativeTime } from "../format";
import { IconClock, IconPlayerStop, IconRepeat } from "../icons";
import type { Task } from "../types";
import { isActive, useAct, useTasks } from "../work";

const STATUS: Record<Task["status"], { label: string; color: string }> = {
  queued: { label: "Waiting", color: "gray" },
  running: { label: "Working", color: "blue" },
  done: { label: "Done", color: "teal" },
  failed: { label: "Failed", color: "red" },
  cancelled: { label: "Cancelled", color: "gray" },
};

export function TaskRow({ task }: { task: Task }) {
  const act = useAct();
  const s = STATUS[task.status];
  return (
    <Stack gap={4}>
      <Group justify="space-between" wrap="nowrap" gap="xs" align="flex-start">
        <Text size="sm" fw={600} style={{ minWidth: 0, overflowWrap: "anywhere" }}>{task.title}</Text>
        <Group gap={4} wrap="nowrap">
          <Badge size="sm" variant="light" color={task.cancel_requested ? "gray" : s.color}>{task.cancel_requested && isActive(task) ? "Stopping" : s.label}</Badge>
          {isActive(task) && !task.cancel_requested && (
            <Tooltip label="Cancel. What is finished stays.">
              <ActionIcon variant="subtle" color="red" loading={act.isPending} aria-label={`Cancel: ${task.title}`}
                onClick={() => act.mutate({ run: () => api.cancelTask(task.id) })}><IconPlayerStop size={16} /></ActionIcon>
            </Tooltip>
          )}
          {(task.status === "failed" || task.status === "cancelled") && (
            <Tooltip label="Try again. What was finished is not repeated.">
              <ActionIcon variant="subtle" loading={act.isPending} aria-label={`Try again: ${task.title}`}
                onClick={() => act.mutate({ run: () => api.taskAgain(task.id) })}><IconRepeat size={16} /></ActionIcon>
            </Tooltip>
          )}
        </Group>
      </Group>
      {isActive(task) && <Progress value={task.status === "queued" ? 0 : Math.max(3, task.progress)} animated={task.status === "running"} aria-label={`${Math.round(task.progress)}% done`} />}
      <Text size="xs" c="dimmed">
        {task.message}{task.finished_at && ` · ${relativeTime(task.finished_at)}`}{task.created_by && ` · ${task.created_by}`}
      </Text>
      {task.error && <Text size="xs" c={task.status === "done" ? "orange" : "red"} style={{ whiteSpace: "pre-line", overflowWrap: "anywhere" }} lineClamp={6}>{task.error}</Text>}
    </Stack>
  );
}

export default function TasksButton() {
  const tasks = useTasks();
  const active = tasks.filter(isActive);
  return (
    <Popover width="min(420px, 94vw)" position="bottom-end" withArrow shadow="md">
      <Popover.Target>
        <Button variant={active.length ? "light" : "subtle"} color={active.length ? "blue" : "gray"} size="compact-sm"
          leftSection={<IconClock size={16} aria-hidden />} aria-label={active.length ? `${active.length} task(s) running or waiting` : "Tasks"}>
          <span className="wide-only">{active.length ? `${Math.round(active[0].progress)}%${active.length > 1 ? ` +${active.length - 1}` : ""}` : "Tasks"}</span>
        </Button>
      </Popover.Target>
      <Popover.Dropdown>
        <ScrollArea.Autosize mah={420}>
          <Stack gap="md">
            {tasks.length === 0 && <Text size="sm" c="dimmed">Nothing yet. Fetching and cutting out pictures, publishing and price updates appear here.</Text>}
            {tasks.slice(0, 12).map((t) => <TaskRow key={t.id} task={t} />)}
          </Stack>
        </ScrollArea.Autosize>
      </Popover.Dropdown>
    </Popover>
  );
}
