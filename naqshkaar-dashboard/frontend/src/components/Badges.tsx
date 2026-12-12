// Every status is shown with words as well as colour, so it reads the same to everyone.
import { Badge, Group, Stack, Text, Tooltip } from "@mantine/core";
import { IconAlertTriangle, IconCheck } from "../icons";

import { CONFIDENCE, DIMENSION_SOURCE, explainReason, JOB_STATUS, STATUS_3D } from "../format";
import type { Confidence, JobStatus, Status3D } from "../types";

export function Status3DBadge({ status }: { status: Status3D }) {
  const s = STATUS_3D[status];
  return (
    <Tooltip label={s.help} withArrow>
      <Badge color={s.color} variant="light">{s.label}</Badge>
    </Tooltip>
  );
}

export function JobStatusBadge({ status }: { status: JobStatus }) {
  const s = JOB_STATUS[status];
  return <Badge color={s.color} variant="light">{s.label}</Badge>;
}

export function ConfidenceBadge({ confidence, source }: { confidence: Confidence | null; source: string | null }) {
  const help = source ? DIMENSION_SOURCE[source] ?? source : "No size was found";
  if (!confidence) {
    return (
      <Tooltip label={help} withArrow>
        <Badge color="gray" variant="outline" size="sm">No size</Badge>
      </Tooltip>
    );
  }
  const c = CONFIDENCE[confidence];
  return (
    <Tooltip label={`${c.label} confidence. ${help}.`} withArrow>
      <Badge color={c.color} variant="light" size="sm">{c.label}</Badge>
    </Tooltip>
  );
}

export function ReviewBadge({ reasons, productId }: { reasons: string[]; productId: number }) {
  if (reasons.length === 0) {
    return (
      <Badge color="gray" variant="transparent" size="sm" leftSection={<IconCheck size={12} aria-hidden />}>
        OK
      </Badge>
    );
  }
  const explained = reasons.map((r) => explainReason(r, productId));
  return (
    <Tooltip
      withArrow
      multiline
      w={300}
      label={
        <Stack gap={4}>
          {explained.map((r) => (
            <Text key={r.code + r.help} size="xs"><b>{r.label}.</b> {r.help}</Text>
          ))}
        </Stack>
      }
    >
      <Badge color="orange" variant="light" size="sm" leftSection={<IconAlertTriangle size={12} aria-hidden />}>
        {reasons.length === 1 ? explained[0].label : `${reasons.length} issues`}
      </Badge>
    </Tooltip>
  );
}

export function CategoryLabel({
  category, source, reasons,
}: { category: { name: string } | null; source: "scraped" | "manual"; reasons: string[] }) {
  const conflict = reasons.find((r) => r.startsWith("category_conflict:"));
  return (
    <Group gap={6} wrap="nowrap">
      <Text size="sm" c={category ? undefined : "dimmed"}>{category?.name ?? "No category"}</Text>
      {source === "manual" && (
        <Tooltip label="Chosen by a person (set-category). Scraping never changes it." withArrow>
          <Badge size="xs" variant="outline" color="gray">manual</Badge>
        </Tooltip>
      )}
      {conflict && (
        <Tooltip label={explainReason(conflict, 0).help} withArrow multiline w={260}>
          <Badge size="xs" color="orange" variant="light">check</Badge>
        </Tooltip>
      )}
    </Group>
  );
}
