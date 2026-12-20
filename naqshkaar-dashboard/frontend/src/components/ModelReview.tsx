// The latest model of a product: the 3D view at real size, what the checks found, and the decisions
// a person makes (approve, reject, turn, check again). Approving asks for the things only a person
// can see: the checks measure size, not whether a wall or a rug got built into the model.
import {
  Alert, Anchor, Badge, Button, Checkbox, Group, List, Modal, Stack, Text, Textarea, ThemeIcon, Tooltip,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../api";
import { ASSET_STATUS, formatBytes, relativeTime } from "../format";
import { IconAlertTriangle, IconCheck, IconDownload, IconRotateClockwise, IconX } from "../icons";
import type { Asset, Check } from "../types";
import ModelViewer from "./LazyModelViewer";
import PhotoComparison from "./PhotoComparison";

const FRONT = "Its front faces the pink “front” label";
const LOOK_FOR = [
  "It is this product (not a different item)",
  "Nothing extra was built in: no wall, floor, rug, plant or cushion that is not part of it",
  "It stands the right way up",
  FRONT,
  "Its shape and proportions look right",
];

function CheckRow({ c }: { c: Check }) {
  const icon =
    c.outcome === "pass" ? { color: "teal", el: <IconCheck size={12} /> }
    : c.outcome === "fail" ? { color: "red", el: <IconX size={12} /> }
    : c.outcome === "warn" ? { color: "yellow", el: <IconAlertTriangle size={12} /> }
    : { color: "gray", el: <span style={{ fontSize: 10 }}>…</span> };
  return (
    <List.Item icon={<ThemeIcon size={18} radius="xl" color={icon.color} variant="light" aria-label={c.outcome}>{icon.el}</ThemeIcon>}>
      <Text size="sm" span fw={500}>{c.label}</Text>
      {c.message && <Text size="xs" c="dimmed" span> · {c.message}</Text>}
    </List.Item>
  );
}

export default function ModelReview({ asset, productId }: { asset: Asset; productId: number }) {
  const queryClient = useQueryClient();
  const [approving, setApproving] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const [ticked, setTicked] = useState<boolean[]>(LOOK_FOR.map(() => false));
  const [note, setNote] = useState("");
  const [stretchOk, setStretchOk] = useState(false);
  const refresh = () => {
    for (const key of [["product", productId], ["products"], ["stats"], ["publish"]]) {
      queryClient.invalidateQueries({ queryKey: key });
    }
  };
  const act = useMutation({
    mutationFn: (fn: () => Promise<Asset>) => fn(),
    onSuccess: (a) => {
      notifications.show({ color: "teal", message: ASSET_STATUS[a.status]?.label ?? a.status });
      setApproving(false);
      setRejecting(false);
      refresh();
    },
    onError: (e) => {
      notifications.show({ color: "red", title: "Not done", message: (e as Error).message });
      refresh();
    },
  });

  const status = ASSET_STATUS[asset.status] ?? { label: asset.status, color: "gray" };
  const busy = asset.status === "received" || asset.status === "checking";
  const shown = asset.checks.filter((c) => c.code !== "visual_review");
  const failed = shown.filter((c) => c.outcome === "fail");
  const warned = shown.filter((c) => c.outcome === "warn");

  return (
    <Stack gap="sm">
      <Group justify="space-between">
        <Group gap="xs">
          <Badge color={status.color} variant="light" size="lg">{status.label}</Badge>
          {asset.engine && <Badge variant="outline" color="gray">{asset.engine}</Badge>}
        </Group>
        <Anchor href={asset.file_url} download size="xs">
          <Group gap={4}><IconDownload size={14} aria-hidden />Download GLB</Group>
        </Anchor>
      </Group>

      <ModelViewer url={asset.file_url} target={asset.target_dimensions_cm} fitted={asset.fitted} />
      {!busy && <PhotoComparison asset={asset} busy={act.isPending} onUse={(use) => act.mutate(() => api.usePaint(asset.id, use))} />}

      {busy && <Text size="sm" c="dimmed">Checking the model: fitting it to the product's real size and measuring it…</Text>}
      {asset.check_error && asset.status === "needs_correction" && failed.length === 0 && (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{asset.check_error}</Alert>
      )}

      {shown.length > 0 && !busy && (
        <Stack gap={4}>
          <Text size="sm" fw={600}>
            Checks: {failed.length ? `${failed.length} failed` : "all passed"}
            {warned.length > 0 && `, ${warned.length} to look at`}
          </Text>
          <List spacing={4} size="sm">
            {[...failed, ...warned, ...shown.filter((c) => c.outcome === "pass")].map((c) => <CheckRow key={c.code} c={c} />)}
          </List>
          <Text size="xs" c="dimmed">
            {asset.triangles !== null && `${asset.triangles.toLocaleString()} triangles · `}
            {formatBytes(asset.size_bytes)} as generated · turned {(asset.auto_yaw_deg + asset.yaw_deg) % 360}°
            {asset.checked_at && ` · checked ${relativeTime(asset.checked_at)}`}
          </Text>
        </Stack>
      )}

      {asset.review_note && <Text size="sm">Note from {asset.reviewed_by}: {asset.review_note}</Text>}

      <Group gap="xs">
        {asset.status === "in_review" && (
          <Button color="teal" leftSection={<IconCheck size={16} aria-hidden />} onClick={() => { setTicked(LOOK_FOR.map(() => false)); setApproving(true); }}>
            Approve…
          </Button>
        )}
        {["in_review", "needs_correction", "approved", "stale"].includes(asset.status) && (
          <Button variant="light" color="red" leftSection={<IconX size={16} aria-hidden />} onClick={() => { setNote(""); setRejecting(true); }}>
            Reject…
          </Button>
        )}
        {!busy && asset.status !== "approved" && (
          <>
            <Tooltip label="Turn a quarter turn and check again (use it when the front is on the side)">
              <Button variant="default" leftSection={<IconRotateClockwise size={16} aria-hidden />} onClick={() => act.mutate(() => api.turn(asset.id, 90))} loading={act.isPending}>
                Turn 90°
              </Button>
            </Tooltip>
            <Tooltip label="Turn around and check again (use it when the back faces the front)">
              <Button variant="default" onClick={() => act.mutate(() => api.turn(asset.id, 180))} loading={act.isPending}>Turn 180°</Button>
            </Tooltip>
          </>
        )}
        {/* approved before the light file existed: checking again makes it */}
        {!busy && (["needs_correction", "stale"].includes(asset.status) || (asset.status === "approved" && !asset.web_file_url)) && (
          <Button variant="default" onClick={() => act.mutate(() => api.checkAgain(asset.id))} loading={act.isPending}>
            Check again
          </Button>
        )}
      </Group>

      <Modal opened={approving} onClose={() => setApproving(false)} title="Approve this model" centered size="lg">
        <Stack>
          <Text size="sm">The automatic checks measured the size. Look at the model and confirm what only a person can see:</Text>
          {LOOK_FOR.map((label, i) => (
            <Checkbox
              key={label}
              label={label}
              checked={ticked[i]}
              onChange={(e) => setTicked(ticked.map((t, j) => (j === i ? e.currentTarget.checked : t)))}
            />
          ))}
          {asset.needs_stretch_look && (
            <Checkbox
              label="I compared both shapes on the Review page; the stretch is acceptable"
              checked={stretchOk}
              onChange={(e) => setStretchOk(e.currentTarget.checked)}
            />
          )}
          {warned.length > 0 && (
            <Alert color="yellow" icon={<IconAlertTriangle aria-hidden />}>
              {warned.map((c) => c.label + (c.message ? `: ${c.message}` : "")).join(" · ")}
            </Alert>
          )}
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setApproving(false)}>Cancel</Button>
            <Button color="teal" disabled={!ticked.every(Boolean) || (asset.needs_stretch_look && !stretchOk)} loading={act.isPending} onClick={() => act.mutate(() => api.review(asset.id, "approve", { stretch_ok: stretchOk, front_ok: ticked[LOOK_FOR.indexOf(FRONT)] }))}>
              Approve
            </Button>
          </Group>
        </Stack>
      </Modal>

      <Modal opened={rejecting} onClose={() => setRejecting(false)} title="Reject this model" centered>
        <Stack>
          <Textarea label="What is wrong? (optional)" placeholder="e.g. the rug was built into the model" value={note} onChange={(e) => setNote(e.currentTarget.value)} autosize minRows={2} />
          <Text size="xs" c="dimmed">The product then needs a new model: try another picture or engine.</Text>
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setRejecting(false)}>Cancel</Button>
            <Button color="red" loading={act.isPending} onClick={() => act.mutate(() => api.review(asset.id, "reject", { note }))}>Reject</Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
