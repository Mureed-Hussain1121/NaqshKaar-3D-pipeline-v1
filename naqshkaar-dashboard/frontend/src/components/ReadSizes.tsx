// "Read sizes from this picture": the numbers a program found in the picture; the person says which is which. Nothing is
// filled in by itself.
import { Alert, Button, Group, Loader, Modal, SegmentedControl, SimpleGrid, Stack, Text, TextInput } from "@mantine/core";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../api";
import { feet, small } from "../format";
import { IconAlertTriangle } from "../icons";
import type { Picture } from "../types";
import { useAct } from "../work";

const AXES = ["width", "depth", "height"] as const;
type Axis = (typeof AXES)[number];
const HELP: Record<Axis, string> = { width: "Width: from left to right", depth: "Depth: from front to back", height: "Height: from the floor to the top" };

export default function ReadSizes({ picture, productId, onClose }: { picture: Picture; productId: number; onClose: () => void }) {
  const read = useQuery({ queryKey: ["sizes", picture.id], queryFn: () => api.readSizes(picture.id), staleTime: Infinity, retry: false });
  const product = useQuery({ queryKey: ["product", productId], queryFn: () => api.product(productId) });
  const act = useAct();
  const [axis, setAxis] = useState<Axis>("width");
  const [unit, setUnit] = useState("in");
  const [size, setSize] = useState<Record<Axis, string>>({ width: "", depth: "", height: "" });
  const found = read.data?.found ?? [];
  const bare = found.some((f) => f.cm === null && f.number !== null);
  const take = (value: string) => {
    setSize({ ...size, [axis]: value });
    setAxis(AXES[Math.min(2, AXES.indexOf(axis) + 1)]);
  };
  const ready = AXES.every((a) => size[a].trim());
  return (
    <Modal opened onClose={onClose} size="xl" centered title="Read sizes from this picture">
      <Stack gap="sm">
        {read.isPending && <Group gap="xs"><Loader size="sm" /><Text size="sm">Looking for numbers…</Text></Group>}
        {read.error && <Alert color="orange" icon={<IconAlertTriangle aria-hidden />}>{(read.error as Error).message}</Alert>}
        {read.data && (
          <>
            <Text size="sm">{found.length ? "Choose a side below, then click its number in the picture." : "No number was found in this picture. Type the size if you can read it."}</Text>
            <SegmentedControl value={axis} onChange={(v) => setAxis(v as Axis)} aria-label="Which side" data={AXES.map((a) => ({ value: a, label: a[0].toUpperCase() + a.slice(1) }))} />
            <Text size="xs" c="dimmed">{HELP[axis]}</Text>
            <div className="read-sizes">
              <img src={small(picture.original_url, 1200) ?? ""} alt="The store's picture with its numbers" />
              {found.map((f, n) => (
                <button key={n} type="button" disabled={f.cm === null && f.number === null} aria-label={`${f.text}: this is the ${axis}`} title={f.text}
                  style={{ left: `${f.box[0] * 100}%`, top: `${f.box[1] * 100}%`, width: `${f.box[2] * 100}%`, height: `${f.box[3] * 100}%` }}
                  onClick={() => take(f.cm !== null ? `${f.cm} cm` : `${f.number} ${unit}`)} />
              ))}
            </div>
            {bare && <Group gap="xs"><Text size="sm">Some numbers have no unit. They are</Text><SegmentedControl size="xs" value={unit} onChange={setUnit} aria-label="Unit" data={[{ value: "in", label: "inches" }, { value: "cm", label: "cm" }, { value: "ft", label: "feet" }]} /></Group>}
            <SimpleGrid cols={{ base: 1, xs: 3 }} spacing="xs">
              {AXES.map((a) => {
                const cm = Number(size[a].replace(/\s*cm$/i, ""));
                return <TextInput key={a} size="sm" label={a[0].toUpperCase() + a.slice(1)} value={size[a]} description={cm > 0 ? feet(cm) : " "} onFocus={() => setAxis(a)} onChange={(e) => setSize({ ...size, [a]: e.currentTarget.value })} />;
              })}
            </SimpleGrid>
            <Group justify="flex-end">
              <Button variant="default" onClick={onClose}>Cancel</Button>
              <Button disabled={!ready || !product.data} loading={act.isPending}
                onClick={() => act.mutate({ run: () => api.changeProduct(productId, product.data!.edits.version, { size }), done: "The size is set", then: onClose })}>Use this size</Button>
            </Group>
          </>
        )}
      </Stack>
    </Modal>
  );
}
