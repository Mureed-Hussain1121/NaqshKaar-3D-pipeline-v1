// Keys, how good Fast / Normal / Best are, room on the disk, backups, whether everything is there, the bin, and who did what.
import {
  Alert, Badge, Button, Checkbox, Code, CopyButton, Group, JsonInput, Loader, Modal, Paper, SegmentedControl, Select, Skeleton, Stack, Table, Tabs, Text,
  TextInput, Title,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";

import { api } from "../api";
import HistoryList from "../components/HistoryList";
import { absoluteTime, formatBytes, relativeTime } from "../format";
import { IconAlertTriangle, IconCheck, IconDatabase, IconInfoCircle, IconX } from "../icons";
import type { BinItem, DashboardSettings, HistoryItem, Quality } from "../types";
import { useAct } from "../work";

const TABS = [["health", "Health"], ["keys", "Keys"], ["quality", "Quality"], ["stores", "Stores"], ["storage", "Storage"], ["backups", "Backups"], ["bin", "Bin"], ["history", "History"]] as const;

export default function SettingsPage() {
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "health";
  return (
    <Stack gap="md" maw={980}>
      <Title order={2}>Settings</Title>
      <Tabs value={tab} onChange={(v) => setParams(v && v !== "health" ? { tab: v } : {}, { replace: true })} keepMounted={false}>
        <Tabs.List>{TABS.map(([value, label]) => <Tabs.Tab key={value} value={value}>{label}</Tabs.Tab>)}</Tabs.List>
        <Tabs.Panel value="health" pt="md"><Health /></Tabs.Panel>
        <Tabs.Panel value="keys" pt="md"><Keys /></Tabs.Panel>
        <Tabs.Panel value="quality" pt="md"><QualityPresets /></Tabs.Panel>
        <Tabs.Panel value="stores" pt="md"><ScraperFolder /></Tabs.Panel>
        <Tabs.Panel value="storage" pt="md"><Storage /></Tabs.Panel>
        <Tabs.Panel value="backups" pt="md"><Backups /></Tabs.Panel>
        <Tabs.Panel value="bin" pt="md"><Bin /></Tabs.Panel>
        <Tabs.Panel value="history" pt="md"><History /></Tabs.Panel>
      </Tabs>
    </Stack>
  );
}

const Problem = ({ error }: { error: unknown }) => <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(error as Error).message}</Alert>;

function Health() {
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });
  if (health.isPending) return <Skeleton h={260} />;
  if (health.error) return <Problem error={health.error} />;
  return (
    <Stack gap={6}>
      {health.data.items.map((i) => (
        <Paper key={i.code} withBorder p="sm">
          <Group gap="sm" wrap="nowrap" align="flex-start">
            {i.ok === null ? <IconInfoCircle size={20} color="var(--mantine-color-blue-6)" role="img" aria-label="Optional" />
              : i.ok ? <IconCheck size={20} color="var(--mantine-color-teal-6)" role="img" aria-label="Fine" />
              : <IconX size={20} color="var(--mantine-color-red-6)" role="img" aria-label="Missing" />}
            <div style={{ minWidth: 0 }}><Text size="sm" fw={600}>{i.label}</Text><Text size="sm" c={i.ok === false ? "red" : "dimmed"} style={{ overflowWrap: "anywhere" }}>{i.message}</Text></div>
          </Group>
        </Paper>
      ))}
    </Stack>
  );
}

function Keys() {
  const keys = useQuery({ queryKey: ["keys"], queryFn: api.keys });
  const act = useAct();
  const [name, setName] = useState("");
  const [scope, setScope] = useState<string>("admin");
  const [made, setMade] = useState<{ name: string; key: string } | null>(null);
  const [revoking, setRevoking] = useState<{ id: number; name: string } | null>(null);
  if (keys.isPending) return <Skeleton h={260} />;
  if (keys.error) return <Problem error={keys.error} />;
  return (
    <Stack gap="md">
      <Paper withBorder p="sm">
        <Group align="flex-end" gap="sm">
          <TextInput label="Name" placeholder="Faiq, or Lab PC" value={name} onChange={(e) => setName(e.currentTarget.value)} style={{ flex: "1 1 180px" }} />
          <Select label="For" value={scope} onChange={(v) => setScope(v ?? "admin")} allowDeselect={false} data={[{ value: "admin", label: "A person" }, { value: "worker", label: "A GPU computer" }]} />
          <Button disabled={!name.trim()} loading={act.isPending} onClick={() => act.mutate({ run: () => api.makeKey(name, scope), then: (r: { key: string }) => { setMade({ name, key: r.key }); setName(""); } })}>Make a key</Button>
        </Group>
      </Paper>
      <Stack gap={6}>
        {keys.data.items.map((k) => (
          <Paper key={k.id} withBorder p="sm" opacity={k.revoked_at ? 0.6 : 1}>
            <Group justify="space-between" gap="xs">
              <div><Group gap={6}><Text size="sm" fw={600}>{k.name}</Text><Badge size="sm" variant="light" color={k.scope === "admin" ? "teal" : "grape"}>{k.scope === "admin" ? "Person" : "GPU computer"}</Badge>
                {k.this_one && <Badge size="sm" variant="light">You</Badge>}{k.revoked_at && <Badge size="sm" color="gray">Revoked</Badge>}</Group>
                <Text size="xs" c="dimmed">{k.prefix}… · made {relativeTime(k.created_at)} · {k.last_used_at ? `used ${relativeTime(k.last_used_at)}` : "never used"}</Text></div>
              {!k.revoked_at && !k.this_one && <Button size="xs" variant="subtle" color="red" onClick={() => setRevoking({ id: k.id, name: k.name })}>Revoke</Button>}
            </Group>
          </Paper>
        ))}
      </Stack>
      <Modal opened={!!made} onClose={() => setMade(null)} title={`Key for ${made?.name}`} centered closeOnClickOutside={false}>
        {made && <Stack><Text size="sm">Copy it now: it is shown only this once.</Text><Code block style={{ overflowWrap: "anywhere", whiteSpace: "pre-wrap" }}>{made.key}</Code>
          <Group justify="flex-end"><CopyButton value={made.key}>{({ copied, copy }) => <Button variant="light" onClick={copy}>{copied ? "Copied" : "Copy"}</Button>}</CopyButton><Button onClick={() => setMade(null)}>I have it</Button></Group></Stack>}
      </Modal>
      <Modal opened={!!revoking} onClose={() => setRevoking(null)} title={`Revoke the key of ${revoking?.name}?`} centered>
        <Stack><Text size="sm">Whoever uses it is refused from now on. This cannot be undone; a new key can be made.</Text>
          <Group justify="flex-end"><Button variant="default" onClick={() => setRevoking(null)}>Cancel</Button>
            <Button color="red" loading={act.isPending} onClick={() => act.mutate({ run: () => api.revokeKey(revoking!.id), done: "Revoked", then: () => setRevoking(null) })}>Revoke</Button></Group></Stack>
      </Modal>
    </Stack>
  );
}

function QualityPresets() {
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const act = useAct();
  const [text, setText] = useState<Record<Quality, string> | null>(null);
  const presets = settings.data?.presets;
  useEffect(() => {
    if (presets) setText({ fast: "", normal: "", best: "", ...Object.fromEntries(Object.entries(presets).map(([k, v]) => [k, JSON.stringify(v.params, null, 2)])) });
  }, [presets]);
  if (settings.error) return <Problem error={settings.error} />;
  if (!settings.data || !presets || !text) return <Skeleton h={260} />;
  const save = () => {
    act.mutate({
      run: async () => {
        const value = Object.fromEntries((Object.keys(presets) as Quality[]).map((k) => [k, { label: presets[k].label, params: JSON.parse(text[k] || "{}") as unknown }]));
        return api.setSetting("presets", value as DashboardSettings["presets"]);
      }, done: "Saved",
    });
  };
  return (
    <Stack gap="md">
      <Text size="sm" c="dimmed">What stands behind the three buttons on the Generate page. Empty braces are the engine's own settings. What each setting does: docs/GPU_WORKER_SETUP.md.</Text>
      {(Object.keys(presets) as Quality[]).map((k) => <JsonInput key={k} label={presets[k].label} autosize minRows={2} formatOnBlur value={text[k]} onChange={(v) => setText({ ...text, [k]: v })} validationError="This is not valid JSON" />)}
      <Group justify="flex-end"><Button loading={act.isPending} onClick={save}>Save</Button></Group>
      <div><Text size="sm" fw={600}>Several pictures of one product</Text>
        <Text size="sm" c="dimmed" mb={6}>How they are used unless you choose otherwise. Change it only after the test on the GPU computer (gpu-test several).</Text>
        <SegmentedControl value={settings.data.several_pictures} onChange={(v) => act.mutate({ run: () => api.setSetting("several_pictures", v), done: "Saved" })}
          data={[{ value: "cycle", label: "In turn" }, { value: "route", label: "Best view for each part" }]} /></div>
    </Stack>
  );
}

function Storage() {
  const use = useQuery({ queryKey: ["storage"], queryFn: api.storageUse, staleTime: 30_000 });
  const act = useAct();
  const [codes, setCodes] = useState<string[]>([]);
  if (use.isPending) return <Loader aria-label="Counting the files" />;
  if (use.error) return <Problem error={use.error} />;
  const total = use.data.kinds.reduce((n, k) => n + k.bytes, 0);
  const free = use.data.can_go.filter((g) => codes.includes(g.code)).reduce((n, g) => n + g.bytes, 0);
  return (
    <Stack gap="lg">
      <Stack gap={6}>
        <Text fw={600}>{formatBytes(total)} in all</Text>
        {use.data.kinds.filter((k) => k.files > 0).map((k) => (
          <div key={k.kind}>
            <Group justify="space-between"><Text size="sm">{k.label}</Text><Text size="sm" c="dimmed" className="numeric">{k.files.toLocaleString()} files · {formatBytes(k.bytes)}</Text></Group>
            <div style={{ height: 6, borderRadius: 3, background: "var(--mantine-color-default-hover)" }}><div style={{ height: 6, borderRadius: 3, width: `${Math.max(0.5, (100 * k.bytes) / total)}%`, background: "var(--mantine-primary-color-filled)" }} /></div>
          </div>
        ))}
      </Stack>
      <Stack gap="xs">
        <Text fw={600}>Free up space</Text>
        <Text size="sm" c="dimmed">Only what nobody needs. Generated files, chosen pictures and everything in the bin stay.</Text>
        {use.data.can_go.map((g) => (
          <Paper key={g.code} withBorder p="sm">
            <Checkbox disabled={!g.files} checked={codes.includes(g.code)} onChange={(e) => setCodes(e.currentTarget.checked ? [...codes, g.code] : codes.filter((c) => c !== g.code))}
              label={<><b>{g.label}</b> · {g.files} files · {formatBytes(g.bytes)}</>} />
            {g.some.length > 0 && <details><summary style={{ fontSize: 12 }}>Show the files</summary><Text size="xs" c="dimmed" style={{ whiteSpace: "pre-line", overflowWrap: "anywhere" }}>{g.some.join("\n")}{g.files > g.some.length && `\nand ${g.files - g.some.length} more`}</Text></details>}
          </Paper>
        ))}
        <Group justify="flex-end"><Button disabled={!codes.length} loading={act.isPending} onClick={() => act.mutate({ run: () => api.freeSpace(codes), then: (r: { files: number; bytes: number }) => setCodes((c) => (r ? [] : c)), done: "Freed" })}>Free {formatBytes(free)}</Button></Group>
      </Stack>
    </Stack>
  );
}

/** Where the program that reads the stores is on this computer. */
function ScraperFolder() {
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings });
  const act = useAct();
  const [folder, setFolder] = useState<string | null>(null);
  if (settings.isPending) return <Skeleton h={120} />;
  if (settings.error) return <Problem error={settings.error} />;
  const now = settings.data.scraper_folder;
  return (
    <Stack gap="md">
      <Text size="sm" c="dimmed">The Stores page starts the scraper from this folder. It is usually the folder Naqshkaar-Catalogue-Scapper-v1 beside this project.</Text>
      <Group align="flex-end" gap="sm">
        <TextInput label="Folder of the scraper" value={folder ?? now} onChange={(e) => setFolder(e.currentTarget.value)} style={{ flex: "1 1 300px" }} />
        <Button variant="default" disabled={folder === null || folder === now} loading={act.isPending} onClick={() => act.mutate({ run: () => api.setSetting("scraper_folder", folder), done: "Saved", then: () => setFolder(null) })}>Save the folder</Button>
      </Group>
    </Stack>
  );
}

function Backups() {
  const list = useQuery({ queryKey: ["backups"], queryFn: api.backups });
  const act = useAct();
  const [folder, setFolder] = useState<string | null>(null);
  if (list.isPending) return <Skeleton h={200} />;
  if (list.error) return <Problem error={list.error} />;
  return (
    <Stack gap="md">
      <Group justify="space-between">
        <Text size="sm" c="dimmed" style={{ flex: "1 1 300px" }}>One file with the whole catalogue: products, prices, what people changed, jobs and decisions. Pictures and models are files: copy the folder backend/data for those.</Text>
        <Button leftSection={<IconDatabase size={16} aria-hidden />} loading={act.isPending} onClick={() => act.mutate({ run: api.backUp, done: "Backing up" })}>Back up now</Button>
      </Group>
      <Group align="flex-end" gap="sm"><TextInput label="Folder" value={folder ?? list.data.folder} onChange={(e) => setFolder(e.currentTarget.value)} style={{ flex: "1 1 300px" }} />
        <Button variant="default" disabled={folder === null || folder === list.data.folder} loading={act.isPending} onClick={() => act.mutate({ run: () => api.setSetting("backup_folder", folder), done: "Saved", then: () => setFolder(null) })}>Save the folder</Button></Group>
      {list.data.items.length === 0 ? <Text size="sm" c="dimmed">No backup yet.</Text> : (
        <Table fz="sm"><Table.Tbody>{list.data.items.map((b) => <Table.Tr key={b.name}><Table.Td style={{ overflowWrap: "anywhere" }}>{b.name}</Table.Td><Table.Td>{formatBytes(b.bytes)}</Table.Td><Table.Td title={absoluteTime(b.at)}>{relativeTime(b.at)}</Table.Td></Table.Tr>)}</Table.Tbody></Table>
      )}
    </Stack>
  );
}

const KIND: Record<BinItem["kind"], string> = { product: "Product", model: "Model", picture: "Picture", job: "Job" };

function Bin() {
  const bin = useQuery({ queryKey: ["bin"], queryFn: api.bin });
  const act = useAct();
  const [gone, setGone] = useState<BinItem | null>(null);
  if (bin.isPending) return <Skeleton h={200} />;
  if (bin.error) return <Problem error={bin.error} />;
  return (
    <Stack gap="sm">
      <Text size="sm" c="dimmed">What was deleted stays here for {bin.data.days} days. Then it goes for good, with its files.</Text>
      {bin.data.items.length === 0 && <Text size="sm">The bin is empty.</Text>}
      {bin.data.items.map((i) => (
        <Paper key={`${i.kind} ${i.ref}`} withBorder p="sm">
          <Group justify="space-between" gap="xs">
            <div style={{ minWidth: 0 }}><Group gap={6}><Badge size="sm" variant="light">{KIND[i.kind]}</Badge><Text size="sm" fw={600}>{i.title}</Text></Group>
              <Text size="xs" c="dimmed">{i.deleted_by}, {relativeTime(i.deleted_at)} · goes on {new Date(i.goes_at).toLocaleDateString()}{i.with_its_product && " · its product is in the bin too"}</Text></div>
            <Group gap="xs"><Button size="xs" variant="default" loading={act.isPending} onClick={() => act.mutate({ run: () => api.fromBin(i.kind, i.ref), done: "Put back" })}>Put back</Button>
              <Button size="xs" variant="subtle" color="red" onClick={() => setGone(i)}>Delete for good</Button></Group>
          </Group>
        </Paper>
      ))}
      <Modal opened={!!gone} onClose={() => setGone(null)} title="Delete for good?" centered>
        <Stack><Text size="sm"><b>{gone?.title}</b> and its files are deleted. This cannot be undone.</Text>
          <Group justify="flex-end"><Button variant="default" onClick={() => setGone(null)}>Cancel</Button>
            <Button color="red" loading={act.isPending} onClick={() => act.mutate({ run: () => api.deleteForGood(gone!.kind, gone!.ref), done: "Deleted", then: () => setGone(null) })}>Delete for good</Button></Group></Stack>
      </Modal>
    </Stack>
  );
}

function History() {
  const [older, setOlder] = useState<HistoryItem[]>([]);
  const [end, setEnd] = useState(false);
  const act = useAct();
  const latest = useQuery({ queryKey: ["history"], queryFn: () => api.history() });
  if (latest.isPending) return <Skeleton h={260} />;
  if (latest.error) return <Problem error={latest.error} />;
  const known = new Set(latest.data.items.map((i) => i.id));
  const items = [...latest.data.items, ...older.filter((i) => !known.has(i.id))];
  return (
    <Stack>
      <HistoryList items={items} withProduct />
      {!end && items.length >= 100 && <Button variant="default" loading={act.isPending} onClick={() => act.mutate({ run: () => api.history(items.at(-1)!.id), then: (r: { items: HistoryItem[] }) => { setOlder([...older, ...r.items]); setEnd(r.items.length < 100); } })}>Show older</Button>}
    </Stack>
  );
}
