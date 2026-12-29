// Every product that has an approved model or is in the app: one state each, and the six things that can be done, for one
// or for many. What is done to many is a task with progress.
import { Alert, Anchor, Badge, Button, Checkbox, Group, List, Menu, Modal, Paper, SegmentedControl, Skeleton, Stack, Text, TextInput, Title } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "../api";
import AppView, { isLive } from "../components/AppView";
import { PUBLISH_STATE, relativeTime } from "../format";
import { IconAlertTriangle, IconChevronDown, IconCloudUpload, IconEye, IconInfoCircle, IconSearch } from "../icons";
import type { LiveAction, PublishItem } from "../types";
import { useAct } from "../work";

const GROUPS: { value: string; label: string; has: (i: PublishItem) => boolean }[] = [
  { value: "all", label: "All", has: () => true },
  { value: "ready", label: "Not published", has: (i) => i.state === "ready" },
  { value: "update_ready", label: "Newer here", has: (i) => i.state === "update_ready" },
  { value: "live", label: "Live", has: (i) => isLive(i.state) },
  { value: "hidden", label: "Hidden", has: (i) => i.state === "hidden" },
  { value: "backwards", label: "Wrong way round?", has: (i) => i.may_stand_backwards },
  { value: "blocked", label: "Held back", has: (i) => i.state === "blocked" || i.state === "published_blocked" },
];
const ASK: Record<LiveAction, { title: string; what: string; color?: string }> = {
  publish: { title: "Publish", what: "Uploads their pictures and models and writes their rows. What is live already gets the newer version." },
  again: { title: "Publish again", what: "Everything is written again with new file addresses, also when nothing changed. Use it when the app shows something old." },
  refresh: { title: "Update price and stock", what: "Only price, stock and whether the store still sells them. No files." },
  hide: { title: "Hide from the app", what: "Switched off in the app until you show them again. Saved designs keep them." },
  show: { title: "Show again", what: "Offered in the app again." },
  delete: { title: "Delete from the app", what: "Their rows and files are deleted from the app. Here everything stays, and they can be published again.", color: "red" },
};
const OLD = "older tool";

export default function PublishPage() {
  const [params, setParams] = useSearchParams();
  const group = GROUPS.find((g) => g.value === params.get("state")) ?? GROUPS[0];
  const overview = useQuery({ queryKey: ["publish"], queryFn: api.publishOverview, refetchInterval: 20_000 });
  const act = useAct();
  const [chosen, setChosen] = useState<Set<number>>(new Set());
  const [ask, setAsk] = useState<LiveAction | null>(null);
  const [view, setView] = useState<PublishItem | null>(null);
  const [search, setSearch] = useState("");
  const [sure, setSure] = useState(false);

  const items = overview.data?.items ?? [];
  const list = items.filter((i) => group.has(i) && i.title.toLowerCase().includes(search.trim().toLowerCase()));
  const picked = items.filter((i) => chosen.has(i.product_id));
  const configured = overview.data?.configured ?? false;
  const outdated = items.filter((i) => i.reasons.some((r) => r.includes(OLD)));
  const toggle = (id: number, on: boolean) => setChosen((old) => { const next = new Set(old); if (on) next.add(id); else next.delete(id); return next; });
  const allHere = list.length > 0 && list.every((i) => chosen.has(i.product_id));
  const run = (action: LiveAction) =>
    act.mutate({ run: () => api.bulk({ product_ids: [...chosen], action, sure }), done: "Started: its progress is at the top", then: () => { setAsk(null); setSure(false); setChosen(new Set()); } });

  return (
    <Stack gap="md" maw={1100}>
      <Group justify="space-between">
        <Title order={2}>Publish</Title>
        <Text size="sm" c="dimmed">{items.filter((i) => isLive(i.state)).length} live in the app</Text>
      </Group>

      {overview.data && !configured && (
        <Alert color="yellow" icon={<IconInfoCircle aria-hidden />} title="Supabase is not connected">
          Publishing needs the project's service-role key in <b>backend/.env</b> on this computer. Until then you can look at what the app would get.
        </Alert>
      )}
      {outdated.length > 0 && (
        <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title={`${outdated.length} app version(s) were made by an older tool`}>
          <Group justify="space-between" gap="xs">
            <Text size="sm" style={{ flex: "1 1 300px" }}>Their colours may be wrong. Make them again here, about 16 seconds each, no GPU needed. Then publish the newer versions.</Text>
            <Button size="xs" loading={act.isPending} onClick={() => act.mutate({ run: () => api.remakeLight(), done: "Making the app versions again" })}>Make them again</Button>
          </Group>
        </Alert>
      )}

      <Group gap="sm" align="flex-end">
        <SegmentedControl size="xs" value={group.value} onChange={(v) => setParams(v === "all" ? {} : { state: v }, { replace: true })} style={{ maxWidth: "100%", overflowX: "auto" }}
          aria-label="Which products" data={GROUPS.filter((g) => g.value !== "backwards" || items.some(g.has)).map((g) => ({ value: g.value, label: `${g.label} (${items.filter(g.has).length})` }))} />
        <TextInput size="xs" placeholder="Search" aria-label="Search" leftSection={<IconSearch size={14} aria-hidden />} value={search} onChange={(e) => setSearch(e.currentTarget.value)} />
      </Group>

      {overview.isPending && <Skeleton h={240} />}
      {overview.error && <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(overview.error as Error).message}</Alert>}
      {overview.data && list.length === 0 && <Text c="dimmed">{items.length === 0 ? "Nothing yet: approve a model on the Review page first." : "No product here."}</Text>}

      {list.length > 0 && (
        <Checkbox size="sm" label={`Choose all ${list.length}`} checked={allHere} indeterminate={!allHere && list.some((i) => chosen.has(i.product_id))}
          onChange={(e) => { const on = e.currentTarget.checked; list.forEach((i) => toggle(i.product_id, on)); }} />
      )}
      <Stack gap={6}>
        {list.map((i) => {
          const s = PUBLISH_STATE[i.state];
          const changed = Object.keys(i.changed);
          return (
            <Paper key={i.product_id} withBorder p="sm">
              <Group gap="sm" wrap="nowrap" align="flex-start">
                <Checkbox mt={2} checked={chosen.has(i.product_id)} aria-label={`Choose ${i.title}`} onChange={(e) => toggle(i.product_id, e.currentTarget.checked)} />
                <Stack gap={2} style={{ minWidth: 0, flex: 1 }}>
                  <Group gap="xs"><Anchor component={Link} to={`/products/${i.product_id}?tab=app`} fw={600} size="sm" style={{ overflowWrap: "anywhere" }}>{i.title}</Anchor>
                    <Badge size="sm" variant="light" color={s.color}>{s.label}</Badge>{i.shown_as_a_box && <Badge size="sm" variant="light" color="orange">Shown as a box</Badge>}</Group>
                  {i.may_stand_backwards && <Text size="xs" c="orange">It may stand the wrong way round. <Anchor component={Link} to={`/review/${i.product_id}`} size="xs">Look at it, and turn it around</Anchor></Text>}
                  {changed.length > 0 && <Text size="xs" c="blue">Different here: {changed.map((k) => k.replace(/_/g, " ")).join(", ")}</Text>}
                  {i.reasons.map((r) => <Text key={r} size="xs" c="orange">{r}</Text>)}
                  {i.last_error && <Text size="xs" c="red">The last try failed: {i.last_error}</Text>}
                  <Text size="xs" c="dimmed">{i.retailer}{i.published_at && ` · ${relativeTime(i.published_at)}${i.published_by ? `, ${i.published_by}` : ""}`}</Text>
                </Stack>
                <Button size="xs" variant="default" leftSection={<IconEye size={14} aria-hidden />} onClick={() => setView(i)}><span className="wide-only">What the app gets</span><span className="small-only">Look</span></Button>
              </Group>
            </Paper>
          );
        })}
      </Stack>

      {chosen.size > 0 && (
        <Paper withBorder p="sm" className="bulk-bar" role="region" aria-label="Do something with the chosen products">
          <Group justify="space-between" gap="xs">
            <Text fw={600} size="sm">{chosen.size} chosen</Text>
            <Group gap="xs">
              <Button size="xs" disabled={!configured} leftSection={<IconCloudUpload size={14} aria-hidden />} onClick={() => setAsk("publish")}>Publish</Button>
              <Menu position="top-end" withArrow>
                <Menu.Target><Button size="xs" variant="default" disabled={!configured} rightSection={<IconChevronDown size={14} aria-hidden />}>More</Button></Menu.Target>
                <Menu.Dropdown>
                  {(["again", "refresh", "hide", "show"] as const).map((a) => <Menu.Item key={a} onClick={() => setAsk(a)}>{ASK[a].title}</Menu.Item>)}
                  <Menu.Divider />
                  <Menu.Item color="red" onClick={() => setAsk("delete")}>Delete from the app…</Menu.Item>
                </Menu.Dropdown>
              </Menu>
            </Group>
          </Group>
        </Paper>
      )}

      <Modal opened={ask !== null} onClose={() => { setAsk(null); setSure(false); }} title={ask && `${ASK[ask].title}: ${chosen.size} product(s)`} centered>
        {ask && (
          <Stack>
            <Text size="sm">{ASK[ask].what}</Text>
            <List size="sm" mah={200} style={{ overflow: "auto" }}>{picked.map((i) => <List.Item key={i.product_id}>{i.title}</List.Item>)}</List>
            {ask === "delete" && <Checkbox checked={sure} onChange={(e) => setSure(e.currentTarget.checked)} label={`Yes, delete ${chosen.size} product(s) from the app`} />}
            <Group justify="flex-end"><Button variant="default" onClick={() => setAsk(null)}>Cancel</Button>
              <Button color={ASK[ask].color} disabled={ask === "delete" && !sure} loading={act.isPending} onClick={() => run(ask)}>{ASK[ask].title}</Button></Group>
          </Stack>
        )}
      </Modal>
      <Modal opened={view !== null} onClose={() => setView(null)} title={view?.title} size="xl" centered>
        {view && <AppView productId={view.product_id} title={view.title} />}
      </Modal>
    </Stack>
  );
}
