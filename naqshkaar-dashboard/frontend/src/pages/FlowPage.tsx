// Every product's way to the app on one page: how far it is, what stops it, and who does what next.
import { Alert, Anchor, Badge, Button, Code, Group, Paper, SegmentedControl, SimpleGrid, Skeleton, Stack, Table, Text, Title, Tooltip } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { humanizeSlug, STAGE, WHO } from "../format";
import { IconAlertTriangle, IconPlayerPlay } from "../icons";
import type { FlowItem, Stage, Who } from "../types";

/** Where the next step of this product is done. */
function target(item: FlowItem): string | null {
  if (item.who === "person" && item.stage === "reviewed") return "/publish";
  if (item.who === "person" && item.stage !== "scraped") return `/review/${item.product_id}`;
  if (item.who === "gpu") return "/jobs";
  return null;
}

export default function FlowPage() {
  const queryClient = useQueryClient();
  const [all, setAll] = useState(false);
  const [stage, setStage] = useState<Stage | null>(null);
  const [who, setWho] = useState<Who | "any">("any");
  const flow = useQuery({ queryKey: ["flow", all], queryFn: () => api.flow(all), refetchInterval: 10_000 });
  const go = useMutation({
    mutationFn: api.flowContinue,
    onSuccess: (r) => {
      const parts = [
        r.queued && `${r.queued} job(s) queued`, r.built && `${r.built} built from a photo`,
        r.checked && `${r.checked} model(s) checked`, r.stale && `${r.stale} size(s) changed`,
      ].filter(Boolean);
      notifications.show({ color: r.problems?.length ? "yellow" : "teal",
        message: [parts.join(", ") || "Nothing could go on by itself.", ...(r.problems ?? [])].join(" ") });
      queryClient.invalidateQueries();
    },
    onError: (e) => notifications.show({ color: "red", title: "Not done", message: (e as Error).message }),
  });

  const data = flow.data;
  const items = (data?.items ?? []).filter((i) => (!stage || i.stage === stage) && (who === "any" || i.who === who));
  const preparing = (data?.items ?? []).some((i) => i.who === "dashboard" && i.stage === "size_ok");

  return (
    <Stack gap="md" maw={1200}>
      <Group justify="space-between">
        <Title order={2}>Flow</Title>
        <Group gap="xs">
          {data && data.selected > 0 && (
            <SegmentedControl size="xs" value={all ? "all" : "selected"} onChange={(v) => setAll(v === "all")}
              data={[{ value: "selected", label: `Selected (${data.selected})` }, { value: "all", label: "All products" }]} />
          )}
          <Tooltip label="Queue what is ready, check new models, fit models again when a size changed">
            <Button leftSection={<IconPlayerPlay size={16} aria-hidden />} loading={go.isPending} onClick={() => go.mutate()}>
              Continue
            </Button>
          </Tooltip>
        </Group>
      </Group>

      {flow.isPending && <Skeleton h={300} />}
      {flow.error && <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(flow.error as Error).message}</Alert>}

      {data && (
        <>
          <SimpleGrid cols={{ base: 2, xs: 4, md: 7 }} spacing="xs">
            {data.stages.map((s) => (
              <Paper key={s.code} withBorder p="xs" component="button" type="button" className="stage"
                aria-pressed={stage === s.code} onClick={() => setStage(stage === s.code ? null : s.code)}>
                <Text size="xs" c="dimmed">{STAGE[s.code]}</Text>
                <Text fw={700} size="xl" className="numeric">{s.here}</Text>
              </Paper>
            ))}
          </SimpleGrid>
          <Group gap="xs">
            <Text size="sm" c="dimmed">Next move:</Text>
            {(["any", "person", "dashboard", "gpu", "store", "nobody"] as const).map((w) => (
              <Button key={w} size="compact-sm" variant={who === w ? "filled" : "default"} color={w === "any" ? undefined : WHO[w].color}
                aria-pressed={who === w} onClick={() => setWho(w)}>
                {w === "any" ? "Any" : `${WHO[w].label} (${data.waiting_for[w] ?? 0})`}
              </Button>
            ))}
          </Group>
          {preparing && (
            <Alert color="blue">
              Pictures are fetched and cut out by a command, because it takes a while and needs about 5 GB of memory. On
              this computer run <Code>scripts\run.ps1</Code> (or <Code>naqshkaar-dashboard run</Code>).
            </Alert>
          )}
          {items.length === 0 ? (
            <Text c="dimmed">No product is here{stage || who !== "any" ? " with this filter" : ". Run the scraper first"}.</Text>
          ) : (
            <Table.ScrollContainer minWidth={820}>
              <Table verticalSpacing="xs" highlightOnHover aria-label="Products and their next step">
                <Table.Thead>
                  <Table.Tr><Table.Th>Product</Table.Th><Table.Th>Reached</Table.Th><Table.Th>Next</Table.Th><Table.Th>What to do</Table.Th></Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {items.map((i) => {
                    const to = target(i);
                    return (
                      <Table.Tr key={i.product_id}>
                        <Table.Td>
                          <Anchor href={i.product_url} target="_blank" rel="noopener noreferrer" size="sm" fw={600}>{i.title}</Anchor>
                          <Text size="xs" c="dimmed">#{i.product_id} · {i.store}{i.category && ` · ${humanizeSlug(i.category)}`}</Text>
                        </Table.Td>
                        <Table.Td><Text size="sm">{STAGE[i.stage]}</Text></Table.Td>
                        <Table.Td><Badge variant="light" color={WHO[i.who].color}>{WHO[i.who].label}</Badge></Table.Td>
                        <Table.Td>
                          {to ? <Anchor component={Link} to={to} size="sm">{i.action}</Anchor> : <Text size="sm">{i.action}</Text>}
                          {i.blocker && <Text size="xs" c="orange">{i.blocker}</Text>}
                        </Table.Td>
                      </Table.Tr>
                    );
                  })}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          )}
        </>
      )}
    </Stack>
  );
}
