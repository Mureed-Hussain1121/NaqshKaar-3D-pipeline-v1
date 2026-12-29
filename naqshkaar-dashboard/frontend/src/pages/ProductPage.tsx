// One product, everything about it: what a person can change, its pictures, models, jobs, how it stands in the app, and who
// did what.
import {
  ActionIcon, Alert, Anchor, Badge, Button, Center, Group, Loader, Menu, Modal, Paper, Skeleton, Stack, Table, Tabs, Text, TextInput, Title,
} from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api, ApiError } from "../api";
import AppView from "../components/AppView";
import { Status3DBadge } from "../components/Badges";
import HistoryList from "../components/HistoryList";
import JobCard from "../components/JobCard";
import ModelReview from "../components/ModelReview";
import Pictures from "../components/Pictures";
import ProductForm, { changesOf, keepTyped, type Draft } from "../components/ProductForm";
import ProductThumb from "../components/ProductThumb";
import SetPieces from "../components/SetPieces";
import UploadModel from "../components/UploadModel";
import { ASSET_STATUS, explainReason, formatPrice, formatSize, isActiveJob, relativeTime } from "../format";
import { IconAlertTriangle, IconCube, IconDots, IconExternalLink } from "../icons";
import type { ProductDetail } from "../types";
import { useAct, useRefresh } from "../work";

const FLAT = new Set(["rug", "mirror", "wall_art"]);

function draftOf(p: ProductDetail): Draft {
  const cm = (v: number | null) => (v === null ? "" : `${v} cm`);
  return {
    title: p.title, retailer: p.retailer, category: p.category?.slug ?? null, price: p.price === null ? "" : String(p.price),
    price_date: p.price_checked_at ? new Date(p.price_checked_at).toLocaleDateString("sv") : "", in_stock: p.in_stock !== false,
    width: cm(p.dimensions.width_cm), depth: cm(p.dimensions.depth_cm), height: cm(p.dimensions.height_cm), color: p.color ?? "",
    material: p.material ?? "", description: p.description ?? "", product_url: p.product_url,
    components: (p.components ?? []).map(({ key, ...part }) => ({ ...part, was: key })),
  };
}

export default function ProductPage() {
  const id = Number(useParams().productId);
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") ?? "details";
  const product = useQuery({
    queryKey: ["product", id], queryFn: () => api.product(id),
    refetchInterval: (q) => (q.state.data?.status_3d === "generating" ? 4_000 : false),
  });
  if (product.isPending) return <Skeleton h={500} />;
  if (product.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(product.error as Error).message}</Alert>;
  const p = product.data;
  return (
    <Stack gap="md" maw={1100}>
      <Head p={p} />
      <Reasons p={p} />
      <Tabs value={tab} onChange={(v) => setParams(v && v !== "details" ? { tab: v } : {}, { replace: true })} keepMounted={false}>
        <Tabs.List>
          <Tabs.Tab value="details">Details</Tabs.Tab>
          <Tabs.Tab value="pictures">Pictures ({p.image_count})</Tabs.Tab>
          {p.pieces > 1 && <Tabs.Tab value="set">Pieces ({p.pieces})</Tabs.Tab>}
          <Tabs.Tab value="models">Models ({p.assets.length})</Tabs.Tab>
          <Tabs.Tab value="jobs">Jobs ({p.jobs.length})</Tabs.Tab>
          <Tabs.Tab value="app">In the app</Tabs.Tab>
          <Tabs.Tab value="history">History</Tabs.Tab>
        </Tabs.List>
        {/* kept while another tab is open: what was typed is not lost */}
        <Tabs.Panel value="details" pt="md" keepMounted><Details key={p.id} p={p} /></Tabs.Panel>
        <Tabs.Panel value="pictures" pt="md"><Pictures productId={p.id} flat={FLAT.has(p.category?.slug ?? "")} fromStore={!p.own} /></Tabs.Panel>
        <Tabs.Panel value="set" pt="md"><SetPieces productId={p.id} /></Tabs.Panel>
        <Tabs.Panel value="models" pt="md"><Models p={p} /></Tabs.Panel>
        <Tabs.Panel value="jobs" pt="md">
          <Stack gap="xs">
            {p.jobs.length === 0 && <Text size="sm" c="dimmed">No jobs yet.</Text>}
            {p.jobs.map((j) => <JobCard key={j.id} job={j} />)}
          </Stack>
        </Tabs.Panel>
        <Tabs.Panel value="app" pt="md"><AppView productId={p.id} title={p.title} /></Tabs.Panel>
        <Tabs.Panel value="history" pt="md"><ProductHistory id={p.id} /></Tabs.Panel>
      </Tabs>
    </Stack>
  );
}

function Head({ p }: { p: ProductDetail }) {
  const act = useAct();
  const navigate = useNavigate();
  const [copying, setCopying] = useState(false);
  const [deleting, setDeleting] = useState(false);
  return (
    <Group align="flex-start" wrap="nowrap" gap="md">
      <ProductThumb url={p.primary_image_url} size={88} alt={p.title} />
      <Stack gap={4} style={{ minWidth: 0, flex: 1 }}>
        <Anchor component={Link} to="/products" size="xs">Products</Anchor>
        <Title order={2} style={{ overflowWrap: "anywhere" }}>{p.title}</Title>
        <Text size="sm" c="dimmed">
          {p.retailer}{p.variant_label && ` · ${p.variant_label}`} · {formatPrice(p.price, p.currency)} · {formatSize(p.dimensions)}
          {p.price_checked_at && ` · price seen ${relativeTime(p.price_checked_at)}`}
        </Text>
        <Group gap={6}>
          <Status3DBadge status={p.status_3d} />
          {p.live !== "none" && <Badge variant="light" color={p.live === "live" ? "grape" : "gray"}>{p.live === "live" ? "Live" : "Hidden"}</Badge>}
          {p.own && <Badge variant="light" color="blue">Added by us</Badge>}
          {p.selected && <Badge variant="light" color="yellow">On the working list</Badge>}
          {p.pieces > 1 && <Badge variant="light" color="gray">Set, {p.pieces} pieces</Badge>}
          {!p.is_active && <Badge color="gray">No longer listed by the store</Badge>}
          {p.in_the_bin && <Badge color="red">In the bin</Badge>}
        </Group>
      </Stack>
      <Group gap="xs" wrap="nowrap">
        <Button leftSection={<IconCube size={16} aria-hidden />} onClick={() => navigate(`/generate/${p.id}`)} visibleFrom="xs">Make a model</Button>
        <Menu position="bottom-end" withArrow>
          <Menu.Target><ActionIcon variant="default" size="lg" aria-label="More"><IconDots size={18} /></ActionIcon></Menu.Target>
          <Menu.Dropdown>
            <Menu.Item onClick={() => navigate(`/generate/${p.id}`)} hiddenFrom="xs">Make a model</Menu.Item>
            {p.product_url && <Menu.Item component="a" href={p.product_url} target="_blank" rel="noreferrer" rightSection={<IconExternalLink size={14} aria-hidden />}>Open on {p.retailer}</Menu.Item>}
            <Menu.Item onClick={() => setCopying(true)}>Copy as another colour or size…</Menu.Item>
            <Menu.Item onClick={() => act.mutate({ run: () => api.bulk({ product_ids: [p.id], action: p.selected ? "list_off" : "list_on" }), done: p.selected ? "Off the working list" : "On the working list" })}>
              {p.selected ? "Take off the working list" : "Put on the working list"}
            </Menu.Item>
            <Menu.Divider />
            <Menu.Item color="red" onClick={() => setDeleting(true)}>Delete…</Menu.Item>
          </Menu.Dropdown>
        </Menu>
      </Group>
      {copying && <Copy p={p} onClose={() => setCopying(false)} />}
      <Modal opened={deleting} onClose={() => setDeleting(false)} title="Put this product in the bin?" centered>
        <Stack>
          <Text size="sm">
            {p.live !== "none" && <><b>It is in the app now.</b> Its row and files are deleted from the app first. </>}
            It leaves every list. For 30 days it can be put back (Settings, Bin).
          </Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setDeleting(false)}>Cancel</Button>
            <Button color="red" loading={act.isPending} onClick={() => act.mutate({ run: () => api.toBin("product", p.id, true), done: "In the bin", then: () => navigate("/products") })}>
              {p.live !== "none" ? "Take off the app and put in the bin" : "Put in the bin"}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Group>
  );
}

function Copy({ p, onClose }: { p: ProductDetail; onClose: () => void }) {
  const act = useAct();
  const navigate = useNavigate();
  const [label, setLabel] = useState("");
  const [price, setPrice] = useState(p.price === null ? "" : String(p.price));
  const [size, setSize] = useState({ width: `${p.dimensions.width_cm ?? ""}`, depth: `${p.dimensions.depth_cm ?? ""}`, height: `${p.dimensions.height_cm ?? ""}` });
  const [url, setUrl] = useState(p.product_url);
  return (
    <Modal opened onClose={onClose} title="Another colour or size" centered>
      <Stack>
        <Text size="sm">A new product in the same line. Its pictures and models are its own: they are not copied.</Text>
        <TextInput label="What sets it apart" required placeholder="Blue, or 3 Seater" value={label} onChange={(e) => setLabel(e.currentTarget.value)} />
        <Group grow>{(["width", "depth", "height"] as const).map((k) => (
          <TextInput key={k} label={k[0].toUpperCase() + k.slice(1)} value={size[k]} onChange={(e) => setSize({ ...size, [k]: e.currentTarget.value })} />))}</Group>
        <TextInput label="Price (PKR)" value={price} onChange={(e) => setPrice(e.currentTarget.value)} />
        <TextInput label="Link to its page" value={url} onChange={(e) => setUrl(e.currentTarget.value)} />
        <Group justify="flex-end"><Button variant="default" onClick={onClose}>Cancel</Button>
          <Button disabled={!label.trim()} loading={act.isPending}
            onClick={() => act.mutate({ run: () => api.copyProduct(p.id, { variant_label: label, size, price, product_url: url }), done: "Copied", then: (r: { id: number }) => { onClose(); navigate(`/products/${r.id}?tab=pictures`); } })}>Copy</Button></Group>
      </Stack>
    </Modal>
  );
}

/** What the scraper still asks about, each with the way to settle it. */
function Reasons({ p }: { p: ProductDetail }) {
  const act = useAct();
  if (!p.review_reasons.length) return null;
  const bySize = (r: string) => /^(dimension|multiple_dimension|set_parts_missing)/.test(r);
  return (
    <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title="Held back until these are settled">
      <Stack gap="xs">
        {p.review_reasons.map((raw) => {
          const r = explainReason(raw, p.id);
          return (
            <Group key={raw} justify="space-between" gap="xs" align="flex-start">
              <Text size="sm" style={{ flex: "1 1 260px" }}><b>{r.label}.</b> {r.help}</Text>
              {raw.startsWith("change_held") ? <Button size="xs" variant="default" component={Link} to="/stores">Decide on Stores</Button> : bySize(raw) ? <Text size="sm" c="dimmed">{raw.startsWith("set_parts") ? "Give each piece its size below" : "Set the size below"}</Text> : (
                <Button size="xs" variant="default" loading={act.isPending} onClick={() => act.mutate({ run: () => api.acceptReason(p.id, p.edits.version, raw), done: "Settled" })}>It is right as it is</Button>
              )}
            </Group>
          );
        })}
      </Stack>
    </Alert>
  );
}

function Details({ p }: { p: ProductDetail }) {
  const refresh = useRefresh();
  const act = useAct();
  const [{ version, before }, setBase] = useState(() => ({ version: p.edits.version, before: draftOf(p) }));
  const [draft, setDraft] = useState(before);
  const [others, setOthers] = useState(false); // it changed under what was typed
  if (p.edits.version !== version) {
    const fresh = draftOf(p);
    const next = keepTyped(before, draft, fresh);
    setBase({ version: p.edits.version, before: fresh });
    setDraft(next);
    setOthers(Object.keys(changesOf(fresh, next, p.own)).length > 0);
  }
  const [wrong, setWrong] = useState<{ field: string; message: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const changes = changesOf(before, draft, p.own);
  const dirty = Object.keys(changes).length > 0;
  useEffect(() => {
    if (!dirty) return;
    const stay = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", stay);
    return () => window.removeEventListener("beforeunload", stay);
  }, [dirty]);
  const save = async () => {
    setSaving(true);
    setWrong(null);
    try {
      await api.changeProduct(p.id, p.edits.version, changes);
      setOthers(false);
      refresh();
    } catch (e) {
      const error = e as ApiError;
      setWrong({ field: error.field ?? "", message: error.message });
    }
    setSaving(false);
  };
  const spec = Object.entries((p.attributes?.spec ?? {}) as Record<string, string>);
  return (
    <Stack gap="md" maw={820}>
      <ProductForm draft={draft} onChange={setDraft} edits={p.edits} wrong={wrong} busy={act.isPending || saving}
        onReset={(field) => act.mutate({ run: () => api.changeProduct(p.id, p.edits.version, {}, [field]), done: "Back to the store's value" })} />
      {wrong && !wrong.field && (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{wrong.message} <Anchor component="button" type="button" size="sm" onClick={refresh}>Load it again</Anchor></Alert>
      )}
      {dirty && (
        <Paper withBorder p="sm" className="bulk-bar">
          <Group justify="space-between"><Text size="sm">Not saved yet{others && ". The product was changed meanwhile; what you typed is still here."}</Text>
            <Group gap="xs"><Button variant="default" onClick={() => { setDraft(before); setWrong(null); setOthers(false); }}>Undo</Button><Button loading={saving} onClick={() => void save()}>Save</Button></Group></Group>
        </Paper>
      )}
      {spec.length > 0 && (
        <Stack gap={4}><Text fw={600} size="sm">Specification from the store</Text>
          <Table striped withTableBorder fz="sm"><Table.Tbody>{spec.map(([k, v]) => <Table.Tr key={k}><Table.Th w="35%">{k}</Table.Th><Table.Td>{v}</Table.Td></Table.Tr>)}</Table.Tbody></Table></Stack>
      )}
      <Text size="xs" c="dimmed">Number {p.id} · the store's number {p.source_product_id} · first seen {relativeTime(p.first_seen_at)}{!p.own && ` · last read ${relativeTime(p.last_scraped_at)}`}</Text>
    </Stack>
  );
}

function Models({ p }: { p: ProductDetail }) {
  const act = useAct();
  const [open, setOpen] = useState<string | null>(p.assets[0]?.id ?? null);
  return (
    <Stack gap="md">
      <Group justify="space-between">
        <Text size="sm" c="dimmed">{p.jobs.some((j) => isActiveJob(j.status)) ? "One is being made now." : ""}</Text>
        <Group gap="xs"><UploadModel productId={p.id} /><Button size="xs" component={Link} to={`/generate/${p.id}`} leftSection={<IconCube size={14} aria-hidden />}>Make a model</Button></Group>
      </Group>
      {p.assets.length === 0 && <Center py="lg"><Text size="sm" c="dimmed">No model yet.</Text></Center>}
      {p.assets.map((a) => (
        <Paper key={a.id} withBorder p="sm">
          <Group justify="space-between">
            <Group gap="xs"><Badge variant="light" color={ASSET_STATUS[a.status]?.color}>{ASSET_STATUS[a.status]?.label}</Badge>
              {a.piece && <Badge variant="outline" color="gray">{a.piece}</Badge>}
              <Text size="sm">{a.uploaded_by ? `Uploaded by ${a.uploaded_by}` : a.engine} · {relativeTime(a.created_at)}</Text></Group>
            <Group gap="xs">
              <Button size="xs" variant="default" onClick={() => setOpen(open === a.id ? null : a.id)} aria-expanded={open === a.id}>{open === a.id ? "Close" : "Look at it"}</Button>
              <Button size="xs" variant="subtle" color="red" loading={act.isPending} onClick={() => act.mutate({ run: () => api.toBin("model", a.id), done: "In the bin for 30 days" })}>Delete</Button>
            </Group>
          </Group>
          {open === a.id && <Stack mt="sm"><ModelReview asset={a} productId={p.id} /></Stack>}
        </Paper>
      ))}
    </Stack>
  );
}

function ProductHistory({ id }: { id: number }) {
  const history = useQuery({ queryKey: ["history", id], queryFn: () => api.productHistory(id) });
  if (history.isPending) return <Loader />;
  return <HistoryList items={history.data?.items ?? []} />;
}
