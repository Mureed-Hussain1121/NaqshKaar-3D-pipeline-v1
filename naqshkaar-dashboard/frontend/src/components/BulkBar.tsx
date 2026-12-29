// One thing for many products. What takes a while becomes a task; its progress stands in the header.
import { Button, Checkbox, Group, List, Menu, Modal, NumberInput, Paper, SegmentedControl, Select, Stack, Text } from "@mantine/core";
import { useState } from "react";

import { api } from "../api";
import { IconChevronDown, IconCube, IconX } from "../icons";
import type { Category, ProductSummary, Quality } from "../types";
import { useAct } from "../work";

type Ask = "make" | "category" | "publish" | "again" | "hide" | "show" | "delete" | "bin" | null;
const LIVE: Record<string, { title: string; button: string; what: string }> = {
  publish: { title: "Publish", button: "Publish", what: "Products that are ready appear in the app. The others are listed with what they still need." },
  again: { title: "Publish again", button: "Publish again", what: "Everything is written again with new file addresses, also when nothing changed." },
  hide: { title: "Hide from the app", button: "Hide", what: "They are switched off in the app and can be shown again at any time. Saved designs keep them." },
  show: { title: "Show again", button: "Show", what: "Hidden products are offered in the app again." },
  delete: { title: "Delete from the app", button: "Delete from the app", what: "Their rows and files are deleted from the app. Here everything stays, and they can be published again. Saved designs keep their own copy." },
};

export default function BulkBar({ chosen, categories, onClear }: { chosen: ProductSummary[]; categories: Category[]; onClear: () => void }) {
  const act = useAct();
  const [ask, setAsk] = useState<Ask>(null);
  const [category, setCategory] = useState<string | null>(null);
  const [quality, setQuality] = useState<Quality>("normal");
  const [tries, setTries] = useState<number | string>(2);
  const [sure, setSure] = useState(false);
  const ids = chosen.map((p) => p.id);
  const n = `${ids.length} product${ids.length === 1 ? "" : "s"}`;
  const close = () => { setAsk(null); setSure(false); };
  const go = (action: string, more: object = {}, done?: string) =>
    act.mutate({ run: () => api.bulk({ product_ids: ids, action, ...more }), done: done ?? "Started: its progress is at the top", then: () => { close(); onClear(); } });
  const toBin = () =>
    act.mutate({
      run: async () => { for (const id of ids) await api.toBin("product", id, true); }, done: `${n} put in the bin`, then: () => { close(); onClear(); },
    });
  const live = ask ? LIVE[ask] : undefined;
  return (
    <>
      <Paper withBorder p="sm" className="bulk-bar" role="region" aria-label="Do something with the chosen products">
        <Group justify="space-between" gap="xs">
          <Group gap={6}><Text fw={600} size="sm">{n} chosen</Text>
            <Button size="compact-xs" variant="subtle" color="gray" leftSection={<IconX size={12} aria-hidden />} onClick={onClear}>None</Button></Group>
          <Group gap="xs">
            <Button size="xs" leftSection={<IconCube size={14} aria-hidden />} onClick={() => setAsk("make")}>Make models</Button>
            <Menu position="top-end" withArrow>
              <Menu.Target><Button size="xs" variant="default" rightSection={<IconChevronDown size={14} aria-hidden />}>In the app</Button></Menu.Target>
              <Menu.Dropdown>
                <Menu.Item onClick={() => setAsk("publish")}>Publish</Menu.Item>
                <Menu.Item onClick={() => setAsk("again")}>Publish again</Menu.Item>
                <Menu.Item onClick={() => go("refresh")}>Update price and stock</Menu.Item>
                <Menu.Item onClick={() => setAsk("hide")}>Hide from the app</Menu.Item>
                <Menu.Item onClick={() => setAsk("show")}>Show again</Menu.Item>
                <Menu.Divider />
                <Menu.Item color="red" onClick={() => setAsk("delete")}>Delete from the app…</Menu.Item>
              </Menu.Dropdown>
            </Menu>
            <Menu position="top-end" withArrow>
              <Menu.Target><Button size="xs" variant="default" rightSection={<IconChevronDown size={14} aria-hidden />}>More</Button></Menu.Target>
              <Menu.Dropdown>
                <Menu.Item onClick={() => setAsk("category")}>Change the category…</Menu.Item>
                <Menu.Item onClick={() => go("list_on", {}, "On the working list")}>Put on the working list</Menu.Item>
                <Menu.Item onClick={() => go("list_off", {}, "Off the working list")}>Take off the working list</Menu.Item>
                <Menu.Divider />
                <Menu.Item color="red" onClick={() => setAsk("bin")}>Put in the bin…</Menu.Item>
              </Menu.Dropdown>
            </Menu>
          </Group>
        </Group>
      </Paper>

      <Modal opened={ask === "make"} onClose={close} title={`Make models of ${n}`} centered>
        <Stack>
          <Text size="sm">The best picture of each is fetched and cut out, then a job is queued for the GPU computer. Rugs, mirrors and pictures are built here at once.</Text>
          <SegmentedControl fullWidth value={quality} onChange={(v) => setQuality(v as Quality)} aria-label="Quality"
            data={[{ value: "fast", label: "Fast" }, { value: "normal", label: "Normal" }, { value: "best", label: "Best" }]} />
          <NumberInput label="Tries for each" min={1} max={4} value={tries} onChange={setTries} />
          <Group justify="flex-end"><Button variant="default" onClick={close}>Cancel</Button>
            <Button loading={act.isPending} onClick={() => go("make", { quality, candidates: Number(tries) || 1 })}>Make them</Button></Group>
        </Stack>
      </Modal>
      <Modal opened={ask === "category"} onClose={close} title={`Category of ${n}`} centered>
        <Stack>
          <Select label="New category" searchable value={category} onChange={setCategory} data={categories.map((c) => ({ value: c.slug, label: c.name }))} />
          <Group justify="flex-end"><Button variant="default" onClick={close}>Cancel</Button>
            <Button disabled={!category} loading={act.isPending} onClick={() => go("category", { category }, "Category changed")}>Change it</Button></Group>
        </Stack>
      </Modal>
      <Modal opened={!!live} onClose={close} title={live && `${live.title}: ${n}`} centered>
        <Stack>
          <Text size="sm">{live?.what}</Text>
          <List size="sm" mah={180} style={{ overflow: "auto" }}>{chosen.slice(0, 40).map((p) => <List.Item key={p.id}>{p.title}</List.Item>)}</List>
          {ask === "delete" && <Checkbox checked={sure} onChange={(e) => setSure(e.currentTarget.checked)} label={`Yes, delete ${n} from the app`} />}
          <Group justify="flex-end"><Button variant="default" onClick={close}>Cancel</Button>
            <Button color={ask === "delete" ? "red" : undefined} disabled={ask === "delete" && !sure} loading={act.isPending} onClick={() => ask && go(ask, { sure })}>{live?.button}</Button></Group>
        </Stack>
      </Modal>
      <Modal opened={ask === "bin"} onClose={close} title={`Put ${n} in the bin?`} centered>
        <Stack>
          <Text size="sm">They leave every list, and what is live is deleted from the app first. For 30 days they can be put back (Settings, Bin).</Text>
          <Group justify="flex-end"><Button variant="default" onClick={close}>Cancel</Button><Button color="red" loading={act.isPending} onClick={toBin}>Put in the bin</Button></Group>
        </Stack>
      </Modal>
    </>
  );
}
