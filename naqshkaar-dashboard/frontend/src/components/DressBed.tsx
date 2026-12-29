// "Dress this bed": bedding on a bed's model, only for looks and only in the app's file. Every choice is seen at once; it is
// kept with the button. The mattress is found by itself, and its edges can be corrected.
import { Alert, Button, Checkbox, ColorInput, Group, Loader, Paper, SegmentedControl, Slider, Stack, Switch, Text, Tooltip } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api } from "../api";
import { feet } from "../format";
import { IconAlertTriangle, IconBed } from "../icons";
import type { Asset, BeddingWish, MattressEdges } from "../types";
import { useAct } from "../work";

const NAMES: Record<string, string> = { white: "White", cream: "Cream", grey: "Grey", sage: "Sage", dusty_blue: "Dusty blue" };
const SLIDERS: { key: keyof MattressEdges; label: string; low: (s: { width: number; depth: number; height: number }) => number; high: (s: { width: number; depth: number; height: number }) => number }[] = [
  { key: "top", label: "How high its top is", low: () => 0.15, high: (s) => Math.min(1, s.height) },
  { key: "left", label: "Left edge", low: (s) => -s.width / 2, high: () => -0.2 },
  { key: "right", label: "Right edge", low: () => 0.2, high: (s) => s.width / 2 },
  { key: "back", label: "Edge at the headboard", low: (s) => -s.depth / 2, high: () => -0.2 },
  { key: "front", label: "Edge at the foot", low: () => 0.2, high: (s) => s.depth / 2 },
];

/** `onPreview`: what the 3D view shows meanwhile: the model without bedding, and the bedding over it. */
export default function DressBed({ asset, onPreview }: { asset: Asset; onPreview: (view: { base: string; overlay: string | null } | null) => void }) {
  const info = useQuery({ queryKey: ["bedding", asset.id, asset.checked_at, asset.bedding?.at ?? null], queryFn: () => api.bedding(asset.id), staleTime: Infinity });
  const act = useAct();
  const [wish, setWish] = useState<BeddingWish | null>(null); // null: nothing is being chosen
  const [edges, setEdges] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const show = useRef(onPreview);
  show.current = onPreview;
  const address = useRef<string | null>(null);
  const base = info.data?.bare_url;
  useEffect(() => {
    if (!wish || !base) return;
    const stop = new AbortController();
    const wait = setTimeout(() => {
      setWorking(true);
      api.beddingPreview(asset.id, wish, stop.signal).then((url) => {
        const old = address.current;
        address.current = url;
        show.current({ base, overlay: url });
        setProblem(null);
        setWorking(false);
        if (old) setTimeout(() => URL.revokeObjectURL(old), 4000); // the view may still be reading it
      }, (e: Error) => { if (e.name !== "AbortError") { setProblem(e.message); setWorking(false); } });
    }, 180);
    return () => { clearTimeout(wait); stop.abort(); };
  }, [wish, base, asset.id]);
  useEffect(() => () => { show.current(null); if (address.current) URL.revokeObjectURL(address.current); }, []);

  if (info.isPending) return <Paper withBorder p="sm"><Group gap="xs"><Loader size="xs" /><Text size="sm">Looking for the mattress…</Text></Group></Paper>;
  if (info.error) return <Alert color="orange" p="xs" icon={<IconAlertTriangle aria-hidden />}>{(info.error as Error).message}</Alert>;
  const d = info.data;
  const start: BeddingWish = { colour: d.colour, pillows: d.pillows, add_mattress: d.add_mattress, mattress: d.by_hand ? d.mattress : null };
  const now = wish ?? start;
  const change = (more: Partial<BeddingWish>) => setWish({ ...now, ...more });
  const stop = () => { setWish(null); setProblem(null); setEdges(false); onPreview(null); };
  const on = wish !== null || d.on;
  const shown = now.mattress ?? d.mattress;
  const colour = d.colours[now.colour] ?? now.colour;
  return (
    <Paper withBorder p="sm">
      <Stack gap="xs">
        <Group justify="space-between" wrap="nowrap">
          <Group gap={6} wrap="nowrap"><IconBed size={18} aria-hidden /><Text size="sm" fw={600}>Dress this bed</Text>{working && <Loader size="xs" />}</Group>
          <Switch checked={on} aria-label="Dress this bed" onChange={(e) => {
            if (e.currentTarget.checked) setWish(start);
            else { stop(); if (d.on) act.mutate({ run: () => api.setBedding(asset.id, null), done: "The bedding is gone" }); }
          }} />
        </Group>
        {!on && <Text size="xs" c="dimmed">The store's real photo shows a bare mattress. A duvet and pillows make it look like a bed in a shop. The app says that they are not included.</Text>}
        {d.has_pillows && on && <Text size="xs" c="orange">There seem to be pillows on this model already.</Text>}
        {(problem ?? (on ? d.problem : null)) && <Alert color="orange" p="xs" icon={<IconAlertTriangle aria-hidden />}>{problem ?? d.problem}</Alert>}
        {on && (
          <>
            <Group gap={6} role="group" aria-label="Colour of the duvet">
              {Object.entries(d.colours).map(([key, value]) => (
                <Tooltip key={key} label={NAMES[key] ?? key}>
                  <button type="button" className="swatch" aria-label={NAMES[key] ?? key} aria-pressed={colour.toLowerCase() === value} style={{ background: value }} onClick={() => change({ colour: key })} />
                </Tooltip>
              ))}
              <ColorInput size="xs" w={118} value={colour} onChangeEnd={(v) => /^#[0-9a-f]{6}$/i.test(v) && change({ colour: v })} aria-label="Another colour" withEyeDropper={false} />
            </Group>
            <SegmentedControl size="xs" value={String(now.pillows)} onChange={(v) => change({ pillows: Number(v) })} aria-label="Pillows"
              data={[{ value: "0", label: "No pillows" }, { value: "2", label: "Two" }, { value: "4", label: "Four" }]} />
            <Checkbox size="xs" label="Add a mattress" description="When the photo shows only the frame" checked={now.add_mattress} onChange={(e) => change({ add_mattress: e.currentTarget.checked })} />
            <Button size="compact-xs" variant="subtle" onClick={() => setEdges(!edges)} aria-expanded={edges} style={{ alignSelf: "flex-start" }}>{edges ? "Hide the edges" : "It does not lie right: correct the mattress"}</Button>
            {edges && SLIDERS.map((s) => (
              <div key={s.key}>
                <Text size="xs">{s.label}: {Math.round(Math.abs(shown[s.key]) * 100)} cm ({feet(Math.abs(shown[s.key]) * 100)}){s.key !== "top" && " from the middle"}</Text>
                <Slider size="sm" min={s.low(d.size_m)} max={s.high(d.size_m)} step={0.005} value={shown[s.key]} label={null} aria-label={s.label} thumbLabel={s.label}
                  onChange={(v) => change({ mattress: { ...shown, [s.key]: v } })} />
              </div>
            ))}
            {edges && now.mattress && <Button size="compact-xs" variant="subtle" style={{ alignSelf: "flex-start" }} onClick={() => change({ mattress: null })}>Find the mattress by itself again</Button>}
            {wish && (
              <Group gap="xs" grow>
                <Button size="xs" variant="default" onClick={stop}>Cancel</Button>
                <Button size="xs" loading={act.isPending} disabled={!!problem} onClick={() => act.mutate({ run: () => api.setBedding(asset.id, wish), done: "The app's file is dressed", then: stop })}>Keep it</Button>
              </Group>
            )}
          </>
        )}
      </Stack>
    </Paper>
  );
}
