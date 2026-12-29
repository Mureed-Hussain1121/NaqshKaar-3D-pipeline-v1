// What the app gets from this product: its state, the picture and the model as the app shows them, the row, and what
// differs from what is live. And everything that can be done about it.
import { Alert, Badge, Button, Group, Modal, Skeleton, Stack, Table, Text, TextInput } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../api";
import { PUBLISH_STATE, relativeTime } from "../format";
import { IconAlertTriangle, IconCloudUpload } from "../icons";
import type { LiveAction, PublishResult } from "../types";
import { useAct } from "../work";
import { LazyModelStage } from "./LazyModelViewer";

export const isLive = (state: string) => ["published", "update_ready", "published_blocked"].includes(state);

function shown(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "boolean") return value ? "yes" : "no";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

export default function AppView({ productId, title }: { productId: number; title: string }) {
  const view = useQuery({ queryKey: ["app-view", productId], queryFn: () => api.appView(productId) });
  const act = useAct();
  const [deleting, setDeleting] = useState(false);
  const [name, setName] = useState("");
  if (view.isPending) return <Skeleton h={400} />;
  if (view.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(view.error as Error).message}</Alert>;
  const v = view.data;
  const state = PUBLISH_STATE[v.state];
  const changed = Object.entries(v.changed);
  const go = (action: LiveAction, more: { name?: string } = {}) =>
    act.mutate({
      run: async () => {
        const r: PublishResult = await api.live(productId, action, more);
        if (r.status !== "published") throw new Error(r.message);
        return r;
      },
      done: { publish: "Published", again: "Published again", refresh: "Price and stock are up to date", hide: "Hidden from the app", show: "The app shows it again", delete: "Deleted from the app" }[action],
      then: () => { setDeleting(false); setName(""); },
    });
  const live = isLive(v.state);
  return (
    <Stack gap="md">
      <Group justify="space-between" align="flex-start">
        <Stack gap={4}>
          <Group gap="xs"><Badge size="lg" variant="light" color={state.color}>{state.label}</Badge>
            {v.published_at && <Text size="sm" c="dimmed">since {relativeTime(v.published_at)}{v.published_by && `, ${v.published_by}`}</Text>}</Group>
          {v.reasons.map((r) => <Text key={r} size="sm" c="orange">{r}</Text>)}
          {v.last_error && <Text size="sm" c="red">The last try failed: {v.last_error}</Text>}
          {v.shown_as_a_box && <Text size="sm" c="orange">The app shows a box until the listed size is right: the model had to be stretched too much.</Text>}
          <Text size="sm" c="dimmed">{v.buy_link.why}</Text>
        </Stack>
        <Group gap="xs">
          {(v.state === "ready" || v.state === "update_ready") && <Button leftSection={<IconCloudUpload size={16} aria-hidden />} loading={act.isPending} onClick={() => go("publish")}>{v.state === "ready" ? "Publish" : "Publish the newer version"}</Button>}
          {v.state === "published" && <Button variant="light" loading={act.isPending} onClick={() => go("again")}>Publish again</Button>}
          {v.asset_id && v.reasons.some((r) => r.includes("Make the app version again")) && (
            <Button loading={act.isPending} onClick={() => act.mutate({ run: () => api.remakeLight([v.asset_id!]), done: "Making the app version again, about 16 seconds" })}>Make the app version again</Button>
          )}
          {live && <Button variant="default" loading={act.isPending} onClick={() => go("refresh")}>Update price and stock</Button>}
          {live && <Button variant="default" loading={act.isPending} onClick={() => go("hide")}>Hide from the app</Button>}
          {v.state === "hidden" && <Button loading={act.isPending} onClick={() => go("show")}>Show again</Button>}
          {(live || v.state === "hidden") && <Button variant="subtle" color="red" onClick={() => setDeleting(true)}>Delete from the app…</Button>}
        </Group>
      </Group>

      {changed.length > 0 && (
        <Alert color="blue" title="Different from what is live">
          <Table fz="sm"><Table.Thead><Table.Tr><Table.Th /><Table.Th>In the app</Table.Th><Table.Th>Here</Table.Th></Table.Tr></Table.Thead>
            <Table.Tbody>{changed.map(([k, c]) => <Table.Tr key={k}><Table.Th>{k.replace(/_/g, " ")}</Table.Th><Table.Td style={{ overflowWrap: "anywhere" }}>{shown(c.app)}</Table.Td><Table.Td style={{ overflowWrap: "anywhere" }}>{shown(c.here)}</Table.Td></Table.Tr>)}</Table.Tbody></Table>
        </Alert>
      )}

      <div className="side-by-side">
        <div>
          <div className="photo">{v.picture_url ? <img src={v.picture_url} alt="The picture the app shows" referrerPolicy="no-referrer" /> : <Text p="md" size="sm" c="dimmed">No picture.</Text>}</div>
          <Text size="xs" ta="center" mt={4}>The picture</Text>
        </div>
        <div>
          {v.asset_id ? <LazyModelStage url={`/api/assets/${v.asset_id}/web-file?v=${v.model_version ?? "new"}`} showBox={false} height={300} label="The model as the app shows it" /> : <div className="photo"><Text p="md" size="sm" c="dimmed">No approved model.</Text></div>}
          <Text size="xs" ta="center" mt={4}>The model, in the app's light</Text>
        </div>
      </div>

      {Object.keys(v.row).length > 0 && (
        <details>
          <summary>The whole row</summary>
          <Table withTableBorder fz="xs" mt="xs"><Table.Tbody>
            {Object.entries(v.row).map(([k, value]) => <Table.Tr key={k}><Table.Th w={150}>{k}</Table.Th><Table.Td style={{ overflowWrap: "anywhere" }}>{shown(value)}</Table.Td></Table.Tr>)}
          </Table.Tbody></Table>
        </details>
      )}

      <Modal opened={deleting} onClose={() => setDeleting(false)} title="Delete it from the app?" centered>
        <Stack>
          <Text size="sm">Its row and its files are deleted from the app. Saved designs keep their own copy; it is only not offered any more. Here everything stays, and it can be published again.</Text>
          <TextInput label={<>Type its name: <b>{title}</b></>} value={name} onChange={(e) => setName(e.currentTarget.value)} />
          <Group justify="flex-end"><Button variant="default" onClick={() => setDeleting(false)}>Cancel</Button>
            <Button color="red" loading={act.isPending} disabled={name.trim().toLowerCase() !== title.trim().toLowerCase()} onClick={() => go("delete", { name })}>Delete from the app</Button></Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
