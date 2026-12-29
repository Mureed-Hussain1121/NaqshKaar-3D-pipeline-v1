// Every detail of a product a person can type. For a store's product each changed field shows what the store says, and a
// way back to it. Sizes are typed as people say them: 188 cm, 74 in, 6 ft 2 in; the server reads them.
import { Anchor, Button, Checkbox, Group, NumberInput, Paper, Select, SimpleGrid, Stack, Text, Textarea, TextInput } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { api } from "../api";
import { absoluteTime, feet, relativeTime } from "../format";
import { IconPlus, IconTrash } from "../icons";
import type { EditField, Edits, Piece } from "../types";

export interface Draft {
  title: string; retailer: string; category: string | null; price: string; price_date: string; in_stock: boolean;
  width: string; depth: string; height: string; color: string; material: string; description: string; product_url: string;
  components: Piece[];
}

export const EMPTY: Draft = {
  title: "", retailer: "", category: null, price: "", price_date: new Date().toLocaleDateString("sv"), in_stock: true, width: "", depth: "", height: "",
  color: "", material: "", description: "", product_url: "", components: [],
};

/** Somebody changed the product while this person was typing: the new values, with what was typed kept on top. */
export function keepTyped(old: Draft, typed: Draft, fresh: Draft): Draft {
  const mine = (Object.keys(typed) as (keyof Draft)[]).filter((key) => JSON.stringify(typed[key]) !== JSON.stringify(old[key]));
  return { ...fresh, ...Object.fromEntries(mine.map((key) => [key, typed[key]])) };
}

/** What the server is asked to change: only the fields that differ. */
export function changesOf(before: Draft, now: Draft, own: boolean): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const key of ["title", "description", "color", "material", "product_url", "category", "in_stock"] as const) {
    if (before[key] !== now[key]) out[key] = now[key];
  }
  if (own && before.retailer !== now.retailer) out.retailer = now.retailer;
  if (before.price !== now.price || before.price_date !== now.price_date) {
    out.price = now.price;
    out.price_date = now.price_date;
  }
  if (before.width !== now.width || before.depth !== now.depth || before.height !== now.height) {
    out.size = { width: now.width, depth: now.depth, height: now.height };
  }
  if (JSON.stringify(before.components) !== JSON.stringify(now.components)) out.components = now.components;
  return out;
}

function said(value: unknown): string {
  if (value === null || value === undefined || value === "") return "nothing";
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (Array.isArray(value)) return value.every((v) => typeof v === "string") ? `${value.join(" × ")} cm` : `${value.length} kinds of pieces`;
  return String(value);
}

export default function ProductForm({ draft, onChange, edits, wrong, onReset, busy = false }: {
  draft: Draft;
  onChange: (next: Draft) => void;
  edits?: Edits;
  wrong?: { field: string; message: string } | null;
  onReset?: (field: EditField) => void;
  busy?: boolean;
}) {
  const categories = useQuery({ queryKey: ["categories"], queryFn: api.categories, staleTime: 60_000 });
  const choices = (categories.data ?? []).map((c) => ({ value: c.slug, label: c.name }));
  const own = edits ? edits.own : true;
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) => onChange({ ...draft, [key]: value });
  const error = (field: string) => (wrong?.field === field ? wrong.message : undefined);
  const field = (name: EditField, children: ReactNode) => {
    const c = edits?.changed[name];
    return (
      <div className={c ? "changed" : undefined}>
        {children}
        {c && (
          <Text size="xs" c="dimmed" mt={4}>
            Changed by {c.by} <span title={absoluteTime(c.at)}>{relativeTime(c.at)}</span>. The store says: <b>{said(c.store)}</b>
            {c.store_changed && <Text span size="xs" c="orange"> (it was {said(c.store_then)} then)</Text>}{" "}
            {onReset && <Anchor component="button" type="button" size="xs" disabled={busy} onClick={() => onReset(name)}>Back to the store's value</Anchor>}
          </Text>
        )}
      </div>
    );
  };
  const inFeet = [draft.width, draft.depth, draft.height].map((v) => Number(v.replace(/\s*cm$/i, "")));
  return (
    <Stack gap="md">
      {field("title", <TextInput label="Name" required value={draft.title} error={error("title")} maxLength={200} onChange={(e) => set("title", e.currentTarget.value)} />)}
      <SimpleGrid cols={{ base: 1, sm: 2 }}>
        {own && <TextInput label="Store" required description="The shop that sells it, as people know it" value={draft.retailer} error={error("retailer")} maxLength={40} onChange={(e) => set("retailer", e.currentTarget.value)} />}
        {field("category", <Select label="Category" required searchable description={own ? "What kind of thing it is" : undefined} data={choices} value={draft.category} error={error("category")} onChange={(v) => set("category", v)} />)}
        {field("price", (
          <Group grow align="flex-start" gap="xs">
            <TextInput label="Price (PKR)" required inputMode="decimal" value={draft.price} error={error("price")} onChange={(e) => set("price", e.currentTarget.value)} />
            <TextInput label="Seen on" type="date" value={draft.price_date} max={new Date().toLocaleDateString("sv")} onChange={(e) => set("price_date", e.currentTarget.value)} />
          </Group>
        ))}
        {field("in_stock", <Checkbox mt={{ base: 0, sm: 30 }} label="In stock" checked={draft.in_stock} onChange={(e) => set("in_stock", e.currentTarget.checked)} />)}
      </SimpleGrid>
      {field("size", (
        <>
          <Group grow align="flex-start" gap="xs">
            {(["width", "depth", "height"] as const).map((k) => (
              <TextInput key={k} label={k[0].toUpperCase() + k.slice(1)} required placeholder="188 cm" value={draft[k]} error={!!error("size")} onChange={(e) => set(k, e.currentTarget.value)} />
            ))}
          </Group>
          <Text size="xs" c={error("size") ? "red" : "dimmed"} mt={4}>
            {error("size") ?? (inFeet.every((v) => v > 0) ? `That is ${inFeet.map(feet).join(" × ")}. ` : "") + "Write 188 cm, 74 in or 6 ft 2 in. Width is from left to right, depth from front to back."}
          </Text>
        </>
      ))}
      <SimpleGrid cols={{ base: 1, sm: 2 }}>
        {field("color", <TextInput label="Colour" value={draft.color} error={error("color")} maxLength={100} onChange={(e) => set("color", e.currentTarget.value)} />)}
        {field("material", <TextInput label="Material" value={draft.material} error={error("material")} maxLength={100} onChange={(e) => set("material", e.currentTarget.value)} />)}
      </SimpleGrid>
      {field("product_url", (
        <TextInput label="Link to the store's page" placeholder="https://" value={draft.product_url} error={error("product_url")}
          description={edits ? edits.buy_link.why : "The app shows a Buy link only for a store it knows, with a link on that store's own site. Any other product says “Buy link coming soon”."}
          onChange={(e) => set("product_url", e.currentTarget.value)} />
      ))}
      {field("description", <Textarea label="Description" autosize minRows={2} maxRows={10} maxLength={5000} value={draft.description} error={error("description")} onChange={(e) => set("description", e.currentTarget.value)} />)}
      {field("components", <Pieces pieces={draft.components} choices={choices} error={error("components")} onChange={(v) => set("components", v)} />)}
    </Stack>
  );
}

function Pieces({ pieces, choices, error, onChange }: {
  pieces: Piece[]; choices: { value: string; label: string }[]; error?: string; onChange: (next: Piece[]) => void;
}) {
  const change = (i: number, more: Partial<Piece>) => onChange(pieces.map((p, n) => (n === i ? { ...p, ...more, size_source: "person" } : p)));
  return (
    <Stack gap="xs">
      <Group justify="space-between">
        <div><Text size="sm" fw={500}>Pieces of a set</Text>
          <Text size="xs" c="dimmed">{pieces.length ? "Each kind once, with how many. Every piece has its own size." : "One piece. Add pieces when it is sold as a set, like a bed with two side tables."}</Text></div>
        <Button size="xs" variant="default" leftSection={<IconPlus size={14} aria-hidden />} disabled={pieces.length >= 10}
          onClick={() => onChange([...pieces, { name: "", category: "", quantity: 1 }])}>Add a piece</Button>
      </Group>
      {pieces.map((p, i) => (
        <Paper key={i} withBorder p="xs">
          <Group gap="xs" align="flex-end">
            <TextInput size="xs" label="Name" value={p.name} onChange={(e) => change(i, { name: e.currentTarget.value })} style={{ flex: "2 1 130px" }} />
            <Select size="xs" label="Category" searchable data={choices} value={p.category || null} onChange={(v) => change(i, { category: v ?? "" })} style={{ flex: "2 1 130px" }} />
            <NumberInput size="xs" label="How many" min={1} max={20} value={p.quantity} onChange={(v) => change(i, { quantity: Number(v) || 1 })} style={{ flex: "1 1 70px" }} />
            {(["width", "depth", "height"] as const).map((k) => (
              <TextInput key={k} size="xs" label={k[0].toUpperCase() + k.slice(1)} placeholder="cm" value={p[k] ?? ""} onChange={(e) => change(i, { [k]: e.currentTarget.value })} style={{ flex: "1 1 70px" }} />
            ))}
            <Button size="xs" variant="subtle" color="red" onClick={() => onChange(pieces.filter((_, n) => n !== i))} aria-label={`Remove ${p.name || "this piece"}`}><IconTrash size={16} aria-hidden /></Button>
          </Group>
          {p.size_source && <Text size="xs" c="dimmed" mt={4}>{p.size_source === "store" ? "Size from the store's page" : "Size typed by a person"}</Text>}
        </Paper>
      ))}
      {error && <Text size="xs" c="red">{error}</Text>}
    </Stack>
  );
}
