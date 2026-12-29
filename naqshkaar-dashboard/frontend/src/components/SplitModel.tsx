// Cutting the model of a whole set into its pieces: the model from the front and from above, upright cuts that can be moved,
// added and taken away, and a name for every part between them.
import { Alert, Button, Group, Loader, Modal, NativeSelect, SimpleGrid, Stack, Text } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

import { api } from "../api";
import { IconAlertTriangle, IconRotateClockwise } from "../icons";
import { gridNames, moved, tidy } from "../split";
import type { Asset } from "../types";
import { useAct } from "../work";

type Axis = "x" | "z";

export default function SplitModel({ asset, onClose }: { asset: Asset; onClose: () => void }) {
  const [turn, setTurn] = useState<number | null>(null); // null: the server finds out which side is the front
  const view = useQuery({ queryKey: ["split", asset.id, asset.checked_at, turn], queryFn: () => api.splitView(asset.id, turn), staleTime: Infinity });
  const act = useAct();
  const [x, setX] = useState<number[]>([]);
  const [z, setZ] = useState<number[]>([]);
  const [names, setNames] = useState<(string | null)[][]>([[null]]);
  useEffect(() => {
    if (!view.data) return;
    setX(view.data.x);
    setZ(view.data.z);
    setNames(view.data.names);
  }, [view.data]);
  const change = (axis: Axis, next: number[]) => {
    const before = axis === "x" ? x : z;
    const cuts = tidy(next);
    if (cuts.length !== before.length) setNames(gridNames(names, axis === "x" ? cuts.length : x.length, axis === "z" ? cuts.length : z.length));
    (axis === "x" ? setX : setZ)(cuts);
  };
  const choices = [{ value: "", label: "Leave it out" }, ...(view.data?.pieces ?? []).map((p) => ({ value: p.key, label: p.name }))];
  const named = names.flat().some(Boolean);
  return (
    <Modal opened onClose={onClose} size="xl" centered title="Split the model of the set">
      {view.isPending && <Group justify="center" py="xl"><Loader /><Text size="sm">Drawing the model from the front and from above…</Text></Group>}
      {view.error && <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(view.error as Error).message}</Alert>}
      {view.data && (
        <Stack gap="sm">
          <Text size="sm">
            {view.data.how === "gaps" ? "The cuts are where the model has gaps." : view.data.how === "sizes" ? "No gap was found: the cuts are where the listed sizes say one piece ends." : "No cut could be suggested: add one."}{" "}
            Drag a line to move it, or use the arrow keys.
          </Text>
          <Group gap="xs"><Text size="sm" style={{ flex: "1 1 240px" }}>Is the back of the set at the top?</Text>
            <Button size="xs" variant="default" leftSection={<IconRotateClockwise size={14} aria-hidden />} onClick={() => setTurn((view.data.turn + 270) % 360)}>Turn it</Button></Group>
          <Sheet title="From above, the back at the top" picture={view.data.above} shape={view.data.size_m[0] / view.data.size_m[2]} x={x} z={z} onX={(v) => change("x", v)} onZ={(v) => change("z", v)}>
            {names.map((row, r) => row.map((name, c) => {
              const left = [0, ...x, 1], top = [0, ...z, 1];
              return (
                <div key={`${r} ${c}`} className="split-cell" data-off={!name} style={{ left: `${left[c] * 100}%`, width: `${(left[c + 1] - left[c]) * 100}%`, top: `${top[r] * 100}%`, height: `${(top[r + 1] - top[r]) * 100}%` }}>
                  <span className="split-letter">{letter(r * row.length + c)}</span>
                </div>
              );
            }))}
          </Sheet>
          <SimpleGrid cols={{ base: 1, xs: 2, sm: 3 }} spacing="xs">
            {names.map((row, r) => row.map((name, c) => (
              <NativeSelect key={`${r} ${c}`} size="xs" label={`Part ${letter(r * row.length + c)} is`} data={choices} value={name ?? ""}
                onChange={(e) => { const v = e.currentTarget.value || null; setNames(names.map((line, i) => (i === r ? line.map((n, j) => (j === c ? v : n)) : line))); }} />
            )))}
          </SimpleGrid>
          <Sheet title="From the front" picture={view.data.front} shape={view.data.size_m[0] / view.data.size_m[1]} x={x} onX={(v) => change("x", v)} />
          <Group gap="xs">
            <Button size="xs" variant="default" disabled={x.length >= 6} onClick={() => change("x", [...x, widest(x)])}>Add a cut from front to back</Button>
            <Button size="xs" variant="default" disabled={z.length >= 6} onClick={() => change("z", [...z, widest(z)])}>Add a cut from left to right</Button>
            {(x.length > 0 || z.length > 0) && <Text size="xs" c="dimmed">Drag a line off the picture to take it away.</Text>}
          </Group>
          <Text size="xs" c="dimmed">Two parts with the same name are equal pieces: the fuller one is used for both. A cut through solid material is closed. Every part becomes a model of its own, fitted to its piece's size, and waits for your review.</Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={onClose}>Cancel</Button>
            <Button loading={act.isPending} disabled={!named} onClick={() => act.mutate({ run: () => api.split(asset.id, { x, z, names, turn: view.data.turn }), done: "Split. The pieces are being checked.", then: onClose })}>Split it</Button>
          </Group>
        </Stack>
      )}
    </Modal>
  );
}

const letter = (n: number) => String.fromCharCode(65 + (n % 26)) + (n > 25 ? Math.floor(n / 26) : "");

/** The middle of the widest part: where a new cut starts. */
function widest(cuts: number[]): number {
  const edges = [0, ...cuts, 1];
  const n = edges.slice(1).reduce((best, e, i) => (e - edges[i] > edges[best + 1] - edges[best] ? i : best), 0);
  return (edges[n] + edges[n + 1]) / 2;
}

function Sheet({ title, picture, shape, x, z = [], onX, onZ, children }: {
  title: string; picture: string; shape: number; x: number[]; z?: number[]; onX: (next: number[]) => void; onZ?: (next: number[]) => void; children?: ReactNode;
}) {
  const area = useRef<HTMLDivElement>(null);
  const held = useRef<{ axis: Axis; n: number } | null>(null);
  const at = (e: PointerEvent) => {
    const r = area.current!.getBoundingClientRect();
    return { x: (e.clientX - r.left) / r.width, z: (e.clientY - r.top) / r.height };
  };
  const line = (axis: Axis, value: number, n: number, cuts: number[], change: (next: number[]) => void) => (
    <div key={`${axis}${n}`} role="slider" tabIndex={0} aria-label={`${axis === "x" ? "Cut from front to back" : "Cut from left to right"} ${n + 1}`} aria-orientation={axis === "x" ? "horizontal" : "vertical"}
      aria-valuemin={1} aria-valuemax={99} aria-valuenow={Math.round(value * 100)} className="split-line" data-axis={axis} style={axis === "x" ? { left: `${value * 100}%` } : { top: `${value * 100}%` }}
      onPointerDown={(e) => { held.current = { axis, n }; e.currentTarget.setPointerCapture(e.pointerId); }}
      onPointerMove={(e) => { if (held.current?.axis === axis && held.current.n === n) change(moved(cuts, n, Math.min(1.05, Math.max(-0.05, at(e)[axis])))); }}
      onPointerUp={() => { held.current = null; change(cuts.filter((c) => c > 0.005 && c < 0.995)); }}
      onKeyDown={(e: KeyboardEvent) => {
        const step = { ArrowLeft: -0.005, ArrowUp: -0.005, ArrowRight: 0.005, ArrowDown: 0.005 }[e.key];
        if (step) { e.preventDefault(); change(moved(cuts, n, Math.min(0.99, Math.max(0.01, value + step)))); }
        if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); change(cuts.filter((_, i) => i !== n)); }
      }} />
  );
  return (
    <div>
      <Text size="xs" c="dimmed" mb={4}>{title}</Text>
      <div ref={area} className="split-sheet" style={{ aspectRatio: String(shape), maxWidth: `${Math.round(42 * shape)}vh` }}>
        <img src={picture} alt={title} draggable={false} />
        {children}
        {x.map((v, n) => line("x", v, n, x, onX))}
        {onZ && z.map((v, n) => line("z", v, n, z, onZ))}
      </div>
    </div>
  );
}
