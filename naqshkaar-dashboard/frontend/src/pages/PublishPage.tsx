// Approved products, and getting them into Supabase where Naqshkaar reads them.
// Every publish is confirmed; "Preview" shows the exact row and file names without writing anything.
import {
  Alert, Anchor, Badge, Button, Code, Group, List, Modal, ScrollArea, Skeleton, Stack, Table, Text,
  Title, Tooltip,
} from "@mantine/core";
import { modals } from "@mantine/modals";
import { notifications } from "@mantine/notifications";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { PUBLISH_STATE, relativeTime } from "../format";
import { IconAlertTriangle, IconCloudUpload, IconEye, IconInfoCircle, IconRefresh } from "../icons";
import type { PublishItem, PublishResult } from "../types";

export default function PublishPage() {
  const queryClient = useQueryClient();
  const overview = useQuery({ queryKey: ["publish"], queryFn: api.publishOverview, refetchInterval: 15_000 });
  const [preview, setPreview] = useState<PublishResult | null>(null);
  const refresh = () => {
    for (const key of [["publish"], ["products"], ["stats"], ["product"]]) queryClient.invalidateQueries({ queryKey: key });
  };
  const report = (r: PublishResult) =>
    notifications.show({
      color: r.status === "published" ? "teal" : r.status === "failed" ? "red" : "yellow",
      title: r.status === "published" ? "Published" : r.status === "failed" ? "Publishing failed" : "Not published",
      message: r.message,
      autoClose: r.status === "published" ? 4000 : false,
    });
  const publishOne = useMutation({
    mutationFn: (id: number) => api.publish(id),
    onSuccess: (r) => { report(r); refresh(); },
    onError: (e) => notifications.show({ color: "red", title: "Publishing failed", message: (e as Error).message }),
  });
  const previewOne = useMutation({ mutationFn: (id: number) => api.publish(id, { dry_run: true }), onSuccess: setPreview });
  const publishAll = useMutation({
    mutationFn: async (ids: number[]) => {
      const results: PublishResult[] = [];
      for (const id of ids) results.push(await api.publish(id)); // one at a time: easy on Supabase
      return results;
    },
    onSuccess: (results) => {
      const ok = results.filter((r) => r.status === "published").length;
      notifications.show({ color: ok === results.length ? "teal" : "yellow", title: `Published ${ok} of ${results.length}`,
        message: results.filter((r) => r.status !== "published").map((r) => `#${r.product_id}: ${r.message}`).join(" ") || "All done." });
      refresh();
    },
  });
  const refreshPrices = useMutation({
    mutationFn: api.publishRefresh,
    onSuccess: (c) => { notifications.show({ color: c.failed ? "yellow" : "teal", message: `Updated ${c.updated} product(s) in Supabase${c.failed ? `, ${c.failed} failed` : ""}.` }); refresh(); },
    onError: (e) => notifications.show({ color: "red", message: (e as Error).message }),
  });

  const items = overview.data?.items ?? [];
  const ready = items.filter((i) => i.state === "ready" || i.state === "update_ready");
  const configured = overview.data?.configured ?? false;

  const confirmPublish = (item: PublishItem) =>
    modals.openConfirmModal({
      title: item.state === "update_ready" ? "Publish the newer model?" : "Publish to Naqshkaar?",
      children: (
        <Text size="sm">
          “{item.title}” will appear in Naqshkaar with its approved model, thumbnail, price and size.
          {item.state === "update_ready" && " The model in Naqshkaar is replaced by the newer one."}
        </Text>
      ),
      labels: { confirm: "Publish", cancel: "Cancel" },
      onConfirm: () => publishOne.mutate(item.product_id),
    });
  const confirmAll = () =>
    modals.openConfirmModal({
      title: `Publish ${ready.length} product(s)?`,
      children: (
        <Stack gap={4}>
          <Text size="sm">These appear in Naqshkaar:</Text>
          <List size="sm">{ready.map((i) => <List.Item key={i.product_id}>{i.title}</List.Item>)}</List>
        </Stack>
      ),
      labels: { confirm: "Publish all", cancel: "Cancel" },
      onConfirm: () => publishAll.mutate(ready.map((i) => i.product_id)),
    });

  return (
    <Stack gap="md" maw={1100}>
      <Group justify="space-between">
        <Title order={2}>Publish</Title>
        <Group gap="xs">
          <Tooltip label="Bring price, stock and 'still sold' of everything published up to date. Uploads nothing.">
            <Button variant="default" leftSection={<IconRefresh size={16} aria-hidden />} disabled={!configured}
              loading={refreshPrices.isPending} onClick={() => refreshPrices.mutate()}>
              Update prices & stock
            </Button>
          </Tooltip>
          <Button leftSection={<IconCloudUpload size={16} aria-hidden />} disabled={!configured || ready.length === 0}
            loading={publishAll.isPending} onClick={confirmAll}>
            Publish all ready ({ready.length})
          </Button>
        </Group>
      </Group>

      {overview.data && !configured && (
        <Alert color="yellow" icon={<IconInfoCircle aria-hidden />} title="Supabase is not connected yet">
          <Stack gap={4}>
            <Text size="sm">Publishing needs the project's service-role key, kept only on this machine:</Text>
            <List size="sm" type="ordered">
              <List.Item>Supabase dashboard → Project Settings → API → copy the <b>service_role</b> key.</List.Item>
              <List.Item>Put it in <Code>naqshkaar-dashboard/backend/.env</Code> as <Code>SUPABASE_SERVICE_KEY=...</Code> (never in git or a chat).</List.Item>
              <List.Item>Restart the dashboard, then run <Code>naqshkaar-dashboard supabase-check</Code>.</List.Item>
            </List>
            <Text size="sm" c="dimmed">Until then, “Preview” shows exactly what would be written.</Text>
          </Stack>
        </Alert>
      )}

      {overview.isPending && <Skeleton h={200} />}
      {overview.error && <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(overview.error as Error).message}</Alert>}
      {overview.data && items.length === 0 && (
        <Text c="dimmed">No approved models yet. Approve one on the Generate 3D page; it appears here.</Text>
      )}

      {items.length > 0 && (
        <Table.ScrollContainer minWidth={800}>
          <Table verticalSpacing="sm" highlightOnHover aria-label="Approved products">
            <Table.Thead>
              <Table.Tr><Table.Th>Product</Table.Th><Table.Th>State</Table.Th><Table.Th>Details</Table.Th><Table.Th /></Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {items.map((item) => {
                const state = PUBLISH_STATE[item.state];
                const canPublish = item.state === "ready" || item.state === "update_ready";
                return (
                  <Table.Tr key={item.product_id}>
                    <Table.Td>
                      <Anchor component={Link} to={`/generate/${item.product_id}`} fw={600} size="sm">{item.title}</Anchor>
                    </Table.Td>
                    <Table.Td><Badge color={state.color} variant="light">{state.label}</Badge></Table.Td>
                    <Table.Td>
                      <Stack gap={2}>
                        {item.reasons.map((r) => <Text key={r} size="xs" c="orange">{r}</Text>)}
                        {item.last_error && <Text size="xs" c="red">Last attempt failed: {item.last_error}</Text>}
                        {item.published_at && <Text size="xs" c="dimmed">Published {relativeTime(item.published_at)} · {item.model_path}</Text>}
                      </Stack>
                    </Table.Td>
                    <Table.Td>
                      <Group gap="xs" justify="flex-end" wrap="nowrap">
                        <Button size="xs" variant="default" leftSection={<IconEye size={14} aria-hidden />}
                          disabled={item.reasons.length > 0} loading={previewOne.isPending && previewOne.variables === item.product_id}
                          onClick={() => previewOne.mutate(item.product_id)}>
                          Preview
                        </Button>
                        <Button size="xs" disabled={!configured || !canPublish}
                          loading={publishOne.isPending && publishOne.variables === item.product_id}
                          onClick={() => confirmPublish(item)}>
                          {item.state === "update_ready" ? "Publish update" : "Publish"}
                        </Button>
                      </Group>
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      )}

      <Modal opened={preview !== null} onClose={() => setPreview(null)} title="What would be written to Supabase" size="lg" centered>
        {preview && (
          <Stack gap="xs">
            <Text size="sm">{preview.message}</Text>
            {preview.model_path && <Text size="sm">Model: <Code>{preview.model_path}</Code></Text>}
            {preview.thumbnail_path && <Text size="sm">Thumbnail: <Code>{preview.thumbnail_path}</Code></Text>}
            <ScrollArea.Autosize mah={380}>
              <Table withTableBorder fz="xs">
                <Table.Tbody>
                  {Object.entries(preview.row).map(([k, v]) => (
                    <Table.Tr key={k}><Table.Th w={160}>{k}</Table.Th><Table.Td style={{ wordBreak: "break-word" }}>{v === null ? "—" : String(v)}</Table.Td></Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </ScrollArea.Autosize>
          </Stack>
        )}
      </Modal>
    </Stack>
  );
}
