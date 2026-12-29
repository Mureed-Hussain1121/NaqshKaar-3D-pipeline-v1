// The stores: when they were read and how it went, reading them again, the daily run, and what is held back with a way to
// settle each product on the spot. The scraper stays its own program; this page starts it, follows it and stops it.
import {
  Alert, Anchor, Badge, Button, Checkbox, Group, List, Modal, Paper, Progress, ScrollArea, Select, Skeleton, Stack, Switch, Table, Text,
  TextInput, ThemeIcon, Title,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "../api";
import { absoluteTime, duration, formatPrice, formatSize, humanizeSlug, relativeTime } from "../format";
import { IconAlertTriangle, IconCheck, IconPlayerStop, IconRefresh, IconX } from "../icons";
import type { HeldFix, HeldProduct, RunLine, Schedule, StoreInfo, StoreRun, StoreWay, Task } from "../types";
import { isActive, useAct } from "../work";

const RUN: Record<StoreRun["status"], { label: string; color: string }> = {
  running: { label: "Running", color: "blue" }, success: { label: "Good", color: "teal" }, suspect: { label: "Look at it", color: "yellow" },
  failed: { label: "Failed", color: "red" }, stopped: { label: "Stopped", color: "gray" },
};

export default function StoresPage() {
  const all = useQuery({ queryKey: ["stores"], queryFn: api.stores, refetchInterval: (q) => (q.state.data?.running ? 4_000 : 30_000) });
  if (all.isPending) return <Skeleton h={420} />;
  if (all.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(all.error as Error).message}</Alert>;
  const { stores, running, schedule, ways } = all.data;
  return (
    <Stack gap="lg" maw={1100}>
      <div>
        <Title order={2}>Stores</Title>
        <Text size="sm" c="dimmed">The scraper reads the stores slowly and politely. It obeys their limits, and only one run goes on at a time.</Text>
      </div>
      {running && <Running task={running} />}
      <div className="store-grid">{stores.map((s) => <Store key={s.slug} store={s} ways={ways} busy={!!running} />)}</div>
      {stores.length === 0 && <Text size="sm" c="dimmed">No store is in the database yet: run the scraper's `seed` command once.</Text>}
      <Daily schedule={schedule} stores={stores} key={JSON.stringify(schedule)} />
      <Held stores={stores} />
      <Doctor folder={all.data.folder} />
    </Stack>
  );
}

// ------------------------------------------------------------------------------ one store

function Store({ store, ways, busy }: { store: StoreInfo; ways: Record<StoreWay, string>; busy: boolean }) {
  const act = useAct();
  const [asking, setAsking] = useState(false);
  const last = store.runs[0];
  const run = (way: StoreWay) => act.mutate({ run: () => api.runStore(store.slug, way), done: `${ways[way]}: ${store.name}` });
  return (
    <Paper withBorder p="md">
      <Stack gap="sm">
        <Group justify="space-between">
          <Title order={3}>{store.name}</Title>
          {last && <Badge variant="light" color={RUN[last.status].color}>{RUN[last.status].label}</Badge>}
        </Group>
        <Text size="sm">
          <b>{store.products}</b> products, <b>{store.clean}</b> with nothing to settle.{" "}
          {last ? <>Last read <span title={absoluteTime(last.started_at)}>{relativeTime(last.started_at)}</span>.</> : "It was never read."}
        </Text>
        <Group gap="xs">
          <Button size="xs" leftSection={<IconRefresh size={14} aria-hidden />} loading={act.isPending} disabled={busy} onClick={() => run("known")}>{ways.known}</Button>
          <Button size="xs" variant="default" disabled={busy} onClick={() => setAsking(true)}>{ways.all}…</Button>
        </Group>
        {store.runs.length > 0 && (
          <Table.ScrollContainer minWidth={420}>
            <Table fz="xs" verticalSpacing={4}>
              <Table.Thead><Table.Tr><Table.Th>When</Table.Th><Table.Th>Result</Table.Th><Table.Th>Found</Table.Th><Table.Th>New</Table.Th><Table.Th>Changed</Table.Th><Table.Th>Not read</Table.Th></Table.Tr></Table.Thead>
              <Table.Tbody>
                {store.runs.map((r) => (
                  <Table.Tr key={r.id} title={r.notes ?? undefined}>
                    <Table.Td>{relativeTime(r.started_at)}{r.finished_at && <Text size="xs" c="dimmed">{duration((Date.parse(r.finished_at) - Date.parse(r.started_at)) / 1000)}</Text>}</Table.Td>
                    <Table.Td><Badge size="xs" variant="light" color={RUN[r.status].color}>{RUN[r.status].label}</Badge></Table.Td>
                    <Table.Td className="numeric">{r.found}</Table.Td><Table.Td className="numeric">{r.new}</Table.Td>
                    <Table.Td className="numeric">{r.updated}</Table.Td><Table.Td className="numeric">{r.failed}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
        {last?.notes && last.status !== "success" && <Text size="xs" c="orange">{last.notes}</Text>}
      </Stack>
      <Modal opened={asking} onClose={() => setAsking(false)} title={`Read all of ${store.name}?`} centered>
        <Stack>
          <Text size="sm">Every category is read, with new products. It takes about ten minutes. Products the store does not sell any more are switched off when the run ends well.</Text>
          <Group justify="flex-end"><Button variant="default" onClick={() => setAsking(false)}>Cancel</Button>
            <Button onClick={() => { setAsking(false); run("all"); }}>Read it</Button></Group>
        </Stack>
      </Modal>
    </Paper>
  );
}

// ------------------------------------------------------------------------------ the run that goes on

function says(line: RunLine): string {
  if (line.event === "start") return `Started. ${line.pause_seconds} s between two requests.`;
  if (line.event === "request") return `Request ${line.number} to the store`;
  if (line.event === "product" && /no longer sells/.test(line.detail ?? "")) return `Not sold any more: ${(line.url ?? line.detail ?? "").split("/").at(-1)}`;
  if (line.event === "product") return `${line.kind === "unchanged" ? "The same" : line.kind === "new" ? "New" : line.kind === "updated" ? "Changed" : line.kind === "error" ? "Not read" : "Left out"}: ${line.title ?? ""}${line.detail ? ` (${line.detail})` : ""}`;
  if (line.event === "end") return `Ended: ${line.status}${line.notes?.length ? `. ${line.notes.join("; ")}` : ""}`;
  return line.message ?? "";
}

function Running({ task }: { task: Task }) {
  const act = useAct();
  const log = useQuery({ queryKey: ["run-log", task.id], queryFn: () => api.runLog(task.id), refetchInterval: 2_000 });
  const lines = (log.data?.lines ?? []).filter((l) => l.event !== "product" || l.kind !== "unchanged");
  return (
    <Paper withBorder p="md">
      <Stack gap="xs">
        <Group justify="space-between">
          <Text fw={600}>{task.title}</Text>
          <Button size="xs" color="red" variant="light" leftSection={<IconPlayerStop size={14} aria-hidden />} loading={act.isPending} disabled={task.cancel_requested}
            onClick={() => act.mutate({ run: () => api.cancelTask(task.id), done: "It ends before its next request to the store" })}>{task.cancel_requested ? "Stopping…" : "Stop"}</Button>
        </Group>
        {isActive(task) && <Progress value={100} animated striped size="sm" aria-label="It is running" />}
        <Text size="sm" aria-live="polite">{task.message}</Text>
        <ScrollArea.Autosize mah={220} type="auto">
          <List size="xs" spacing={2} listStyleType="none">{[...lines].reverse().slice(0, 60).map((l, n) => <List.Item key={lines.length - n}><Text size="xs" c={l.event === "error" || l.kind === "error" ? "red" : l.event === "request" ? "dimmed" : undefined}>{says(l)}</Text></List.Item>)}</List>
        </ScrollArea.Autosize>
        <Text size="xs" c="dimmed">You may close this page or restart the dashboard: the run goes on.</Text>
      </Stack>
    </Paper>
  );
}

// ------------------------------------------------------------------------------ every day

function Daily({ schedule, stores }: { schedule: Schedule; stores: StoreInfo[] }) {
  const act = useAct();
  const [plan, setPlan] = useState(schedule);
  const changed = JSON.stringify(plan) !== JSON.stringify(schedule);
  const ready = !plan.on || plan.stores.length > 0;
  return (
    <Paper withBorder p="md">
      <Stack gap="sm">
        <Switch checked={plan.on} onChange={(e) => setPlan({ ...plan, on: e.currentTarget.checked, stores: plan.stores.length ? plan.stores : stores.map((s) => s.slug) })}
          label="Update prices and stock every day" description="While the dashboard runs. If the computer was off at that time, it is made up for when it starts, within 12 hours." />
        {plan.on && (
          <Group gap="lg" align="flex-end">
            <TextInput type="time" label="At" value={plan.at} onChange={(e) => setPlan({ ...plan, at: e.currentTarget.value })} w={130} />
            <Checkbox.Group label="Stores" value={plan.stores} onChange={(v) => setPlan({ ...plan, stores: v })}>
              <Group gap="md" mt={6}>{stores.map((s) => <Checkbox key={s.slug} value={s.slug} label={s.name} />)}</Group>
            </Checkbox.Group>
          </Group>
        )}
        {!ready && <Text size="xs" c="red">Choose at least one store.</Text>}
        {changed && <Group gap="xs"><Button size="xs" disabled={!ready} loading={act.isPending} onClick={() => act.mutate({ run: () => api.setSetting("prices_every_day", plan), done: "Saved" })}>Save</Button>
          <Button size="xs" variant="default" onClick={() => setPlan(schedule)}>Undo</Button></Group>}
        <Text size="xs" c="dimmed">New prices reach the app when you publish them (Publish, “changed since they were published”).</Text>
      </Stack>
    </Paper>
  );
}

// ------------------------------------------------------------------------------ what is held back

function Held({ stores }: { stores: StoreInfo[] }) {
  const [params, setParams] = useSearchParams();
  const code = params.get("held");
  const store = params.get("store");
  const counts = new Map<string, { label: string; count: number }>();
  for (const s of stores) {
    if (store && s.slug !== store) continue;
    for (const h of s.held) counts.set(h.code, { label: h.label, count: (counts.get(h.code)?.count ?? 0) + h.count });
  }
  const list = useQuery({ queryKey: ["held", code, store], queryFn: () => api.held(code!, store), enabled: !!code });
  const go = (next: Record<string, string | null>) => {
    const all = { held: code, store, ...next };
    setParams(Object.fromEntries(Object.entries(all).filter((e): e is [string, string] => !!e[1])), { replace: true });
  };
  return (
    <Stack gap="sm">
      <Group justify="space-between" align="flex-end">
        <div><Title order={3}>Held back</Title><Text size="sm" c="dimmed">These products are not published until a person settles them. Choose a reason.</Text></div>
        <Select size="xs" w={170} clearable placeholder="All stores" aria-label="Store" value={store} onChange={(v) => go({ store: v })} data={stores.map((s) => ({ value: s.slug, label: s.name }))} />
      </Group>
      <div className="reason-grid">
        {[...counts].sort((a, b) => b[1].count - a[1].count).map(([key, h]) => (
          <button key={key} type="button" className="reason" aria-pressed={code === key} onClick={() => go({ held: code === key ? null : key })}>
            <Text span fw={700} className="numeric">{h.count}</Text><Text span size="sm">{h.label}</Text>
          </button>
        ))}
      </div>
      {counts.size === 0 && <Text size="sm" c="teal">Nothing is held back.</Text>}
      {code && list.isPending && <Skeleton h={200} />}
      {code && list.error && <Alert color="red">{(list.error as Error).message}</Alert>}
      {code && list.data && (
        <Stack gap="xs">
          {list.data.items.map((p) => <Settle key={`${p.id} ${p.edit_version} ${p.reasons.join()}`} product={p} fix={list.data.fix} />)}
          {list.data.total > list.data.items.length && <Text size="sm" c="dimmed">{list.data.total - list.data.items.length} more. The next ones appear as these are settled.</Text>}
          {list.data.total === 0 && <Text size="sm" c="teal">All settled.</Text>}
        </Stack>
      )}
    </Stack>
  );
}

function Settle({ product: p, fix }: { product: HeldProduct; fix: HeldFix }) {
  const act = useAct();
  const [size, setSize] = useState(p.size_cm.map((v) => (v === null ? "" : `${v} cm`)));
  const categories = useQuery({ queryKey: ["categories"], queryFn: api.categories, staleTime: 60_000, enabled: fix === "category" });
  const [category, setCategory] = useState(p.suggested ?? p.category);
  const save = (changes: Record<string, unknown>, done: string) => act.mutate({ run: () => api.changeProduct(p.id, p.edit_version, changes), done });
  const right = p.reasons.filter((r) => !/^(dimension|multiple_dimension|set_parts|change_held)/.test(r));
  return (
    <Paper withBorder p="sm">
      <div className="settle">
        <Stack gap={2} style={{ minWidth: 0 }}>
          <Anchor component={Link} to={`/products/${p.id}`} size="sm" fw={600}>{p.title}</Anchor>
          <Text size="xs" c="dimmed">{formatSize({ width_cm: p.size_cm[0], depth_cm: p.size_cm[1], height_cm: p.size_cm[2] })} · {p.category ? humanizeSlug(p.category) : "no category"} · {formatPrice(p.price === null ? null : Number(p.price), "PKR")} · <Anchor href={p.product_url} target="_blank" rel="noopener noreferrer" size="xs">store page</Anchor></Text>
          {fix !== "change" && Object.keys(p.page_says).length > 0 && (
            <div className="page-says"><Text size="xs" c="dimmed">The page says</Text>{Object.entries(p.page_says).map(([k, v]) => <Text key={k} size="xs"><b>{k}</b>: {v}</Text>)}</div>
          )}
        </Stack>
        <Stack gap="xs">
          {fix === "size" && (
            <>
              <Group gap={6} grow wrap="nowrap">
                {["Width", "Depth", "Height"].map((k, i) => <TextInput key={k} size="xs" label={k} placeholder="74 in" value={size[i]} onChange={(e) => setSize(size.map((v, n) => (n === i ? e.currentTarget.value : v)))} />)}
              </Group>
              <Group gap="xs"><Button size="xs" loading={act.isPending} disabled={size.some((v) => !v.trim())} onClick={() => save({ size: { width: size[0], depth: size[1], height: size[2] } }, "The size is set")}>This is its size</Button>
                <Button size="xs" variant="subtle" component={Link} to={`/products/${p.id}?tab=pictures`}>Look at its pictures</Button></Group>
            </>
          )}
          {fix === "category" && (
            <Group gap="xs" align="flex-end">
              <Select size="xs" label="Category" searchable value={category} onChange={setCategory} style={{ flex: "1 1 160px" }} data={(categories.data ?? []).map((c) => ({ value: c.slug, label: c.name }))} />
              <Button size="xs" loading={act.isPending} disabled={!category} onClick={() => save({ category }, "The category is set")}>Set it</Button>
            </Group>
          )}
          {fix === "pieces" && <Button size="xs" component={Link} to={`/products/${p.id}`} style={{ alignSelf: "flex-start" }}>Write down its pieces</Button>}
          {fix === "picture" && <Button size="xs" component={Link} to={`/products/${p.id}?tab=pictures`} style={{ alignSelf: "flex-start" }}>Choose its picture</Button>}
          {fix === "change" && p.changes.map((c) => (
            <div key={c.what}>
              <Text size="sm"><b>{{ price: "Price", name: "Name", pictures: "Pictures" }[c.what]}</b>: {c.what === "price" ? formatPrice(Number(c.old), "PKR") : c.old} is now {c.what === "price" ? formatPrice(Number(c.new), "PKR") : c.new}</Text>
              {c.since && <Text size="xs" c="dimmed">Since {relativeTime(c.since)}</Text>}
              <Group gap="xs" mt={4}>
                <Button size="xs" color="teal" loading={act.isPending} leftSection={<IconCheck size={14} aria-hidden />} onClick={() => act.mutate({ run: () => api.heldChange(p.id, c.what, true), done: "Taken over" })}>The store is right</Button>
                <Button size="xs" variant="default" loading={act.isPending} leftSection={<IconX size={14} aria-hidden />} onClick={() => act.mutate({ run: () => api.heldChange(p.id, c.what, false), done: "Ours is kept" })}>A mistake: keep ours</Button>
              </Group>
            </div>
          ))}
          {(fix === "category" || fix === "picture") && right.map((r) => (
            <Button key={r} size="xs" variant="subtle" style={{ alignSelf: "flex-start" }} loading={act.isPending} onClick={() => act.mutate({ run: () => api.acceptReason(p.id, p.edit_version, r), done: "Settled" })}>It is right as it is</Button>
          ))}
        </Stack>
      </div>
    </Paper>
  );
}

// ------------------------------------------------------------------------------ is everything ready

function Doctor({ folder }: { folder: string }) {
  const look = useQuery({ queryKey: ["doctor"], queryFn: api.doctor, enabled: false, retry: false });
  const icon = { ok: { color: "teal", el: <IconCheck size={12} /> }, warn: { color: "yellow", el: <IconAlertTriangle size={12} /> }, fail: { color: "red", el: <IconX size={12} /> } };
  return (
    <Paper withBorder p="md">
      <Group justify="space-between">
        <div style={{ minWidth: 0, flex: "1 1 260px" }}><Text fw={600}>Is everything ready for a run?</Text>
          <Text size="xs" c="dimmed" style={{ overflowWrap: "anywhere" }}>The scraper is in {folder}. <Anchor component={Link} to="/settings?tab=stores" size="xs">Change</Anchor></Text></div>
        <Button size="xs" variant="default" loading={look.isFetching} onClick={() => void look.refetch()}>Check</Button>
      </Group>
      {look.error && <Alert color="red" mt="sm" p="xs">{(look.error as Error).message}</Alert>}
      {look.data && !look.isFetching && (
        <List mt="sm" size="sm" spacing={6}>
          {look.data.findings.map((f, n) => (
            <List.Item key={n} icon={<ThemeIcon size={18} radius="xl" variant="light" color={icon[f.state].color} aria-label={f.state}>{icon[f.state].el}</ThemeIcon>}>
              {f.store && <b>{f.store}: </b>}{f.text}{f.todo && <Text size="xs" c="dimmed">{f.todo}</Text>}
            </List.Item>
          ))}
        </List>
      )}
    </Paper>
  );
}
