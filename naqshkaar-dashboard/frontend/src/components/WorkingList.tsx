// Every product's way to the app: how far it is, what stops it, and who does what next.
import { Alert, Anchor, Badge, Button, Group, Paper, SimpleGrid, Skeleton, Stack, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { humanizeSlug, STAGE, WHO } from "../format";
import { IconAlertTriangle } from "../icons";
import type { FlowItem, Stage, Who } from "../types";

function target(item: FlowItem): string {
  if (item.who === "person" && item.stage === "reviewed") return "/publish";
  if (item.who === "person" && item.stage !== "scraped") return `/review/${item.product_id}`;
  if (item.who === "gpu") return "/jobs";
  return `/products/${item.product_id}`;
}

export default function WorkingList() {
  const [stage, setStage] = useState<Stage | null>(null);
  const [who, setWho] = useState<Who | "any">("any");
  const flow = useQuery({ queryKey: ["flow"], queryFn: () => api.flow(false), refetchInterval: 15_000 });
  if (flow.isPending) return <Skeleton h={240} />;
  if (flow.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(flow.error as Error).message}</Alert>;
  const items = flow.data.items.filter((i) => (!stage || i.stage === stage) && (who === "any" || i.who === who));
  return (
    <Stack gap="sm">
      <SimpleGrid cols={{ base: 2, xs: 4, md: 7 }} spacing="xs">
        {flow.data.stages.map((s) => (
          <Paper key={s.code} withBorder p="xs" component="button" type="button" className="stage" aria-pressed={stage === s.code}
            onClick={() => setStage(stage === s.code ? null : s.code)}>
            <Text size="xs" c="dimmed">{STAGE[s.code]}</Text>
            <Text fw={700} size="xl" className="numeric">{s.here}</Text>
          </Paper>
        ))}
      </SimpleGrid>
      <Group gap="xs">
        <Text size="sm" c="dimmed">Next move:</Text>
        {(["any", "person", "dashboard", "gpu", "store", "nobody"] as const).map((w) => (
          <Button key={w} size="compact-sm" variant={who === w ? "filled" : "default"} aria-pressed={who === w} onClick={() => setWho(w)}>
            {w === "any" ? "Any" : `${WHO[w].label} (${flow.data.waiting_for[w] ?? 0})`}
          </Button>
        ))}
      </Group>
      <Stack gap={6}>
        {items.map((i) => (
          <Paper key={i.product_id} withBorder p="xs">
            <Group justify="space-between" gap="xs" align="flex-start">
              <div style={{ minWidth: 0, flex: "1 1 240px" }}>
                <Anchor component={Link} to={`/products/${i.product_id}`} size="sm" fw={600}>{i.title}</Anchor>
                <Text size="xs" c="dimmed">{i.store}{i.category && ` · ${humanizeSlug(i.category)}`}{i.pieces > 1 && ` · set, ${i.pieces} pieces`} · {STAGE[i.stage]}</Text>
              </div>
              <div style={{ flex: "2 1 280px" }}>
                <Group gap={6}><Badge size="sm" variant="light" color={WHO[i.who].color}>{WHO[i.who].label}</Badge>
                  <Anchor component={Link} to={target(i)} size="sm">{i.action}</Anchor></Group>
                {i.blocker && <Text size="xs" c="orange">{i.blocker}</Text>}
              </div>
            </Group>
          </Paper>
        ))}
        {items.length === 0 && <Text c="dimmed" size="sm">No product is here with this filter.</Text>}
      </Stack>
    </Stack>
  );
}
