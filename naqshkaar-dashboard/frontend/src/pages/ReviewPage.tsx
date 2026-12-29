// One page to review models quickly: photo, cut-out, the model in the app's light with its size box, every candidate,
// and one key for each decision. What the checks found are notes: the person decides. The model can be seen as it was
// generated and as the app gets it, and two tries side by side.
import { Alert, Anchor, Badge, Button, Checkbox, Group, List, Modal, Paper, SegmentedControl, Select, Skeleton, Stack, Text, Textarea, Title, Tooltip } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";

import { api } from "../api";
import CutoutEditor from "../components/CutoutEditor";
import DressBed from "../components/DressBed";
import { LazyModelStage, LazySetStage } from "../components/LazyModelViewer";
import PhotoComparison from "../components/PhotoComparison";
import { ASSET_STATUS, explainReason, formatBytes, formatPrice, formatSize, sizedImage, small } from "../format";
import { IconAlertTriangle, IconCheck, IconDownload, IconKeyboard, IconRefresh, IconRotateClockwise, IconTrash, IconX } from "../icons";
import { actionFor, KEYS } from "../reviewKeys";
import type { Asset, Check, ReviewItem, SetAnswer } from "../types";

const APPROVING_MEANS = [
  "It is this product, and nothing else was built in (no plant, rug, wall or cushion)",
  "It stands upright",
  "Shape, colours and surface look like the photo",
];
// A set's picture shows every piece, its size only the main one: "it is good" does not say which of the two is meant.
const SET_ANSWERS: [SetAnswer, string][] = [
  ["main_part", "The cut-out shows only the main piece"],
  ["whole_set", "The size covers the whole set"],
];
const idOf = (i: ReviewItem) => (i.piece ? `${i.product.id} ${i.piece}` : String(i.product.id));
const tryName = (a: Asset) => (a.uploaded_by ? "Uploaded" : `Try ${a.candidate + 1}`) + (a.job_id ? ` (${a.job_id.slice(0, 4)})` : "");
const ORDER = { fail: 0, warn: 1, pass: 2, pending: 3 } as const;

function Checks({ checks }: { checks: Check[] }) {
  const [all, setAll] = useState(false);
  const shown = checks.filter((c) => c.code !== "visual_review").sort((a, b) => ORDER[a.outcome] - ORDER[b.outcome]);
  const loud = shown.filter((c) => c.outcome !== "pass");
  return (
    <Stack gap={4}>
      {(all ? shown : loud).map((c) => (
        <Text key={c.code} size="sm" c={c.outcome === "fail" && c.required ? "red" : c.outcome === "pass" ? undefined : "orange"}>
          {c.outcome === "pass" ? <><b>{c.label}</b> {c.message}</> : c.message || c.label}
        </Text>
      ))}
      {loud.length === 0 && <Text size="sm" c="teal">Nothing stands out: {shown.length} checks are fine.</Text>}
      <Anchor component="button" type="button" size="xs" onClick={() => setAll(!all)}>{all ? "Show less" : `Show all ${shown.length} checks`}</Anchor>
    </Stack>
  );
}

function Numbers({ a }: { a: Asset }) {
  const rows: [string, string][] = [
    ["Score", a.metrics.score !== undefined ? String(a.metrics.score) : "—"],
    ["Stretch", a.distortion ? `×${a.distortion.toFixed(3)}` : "—"],
    ["Like the photo", a.metrics.photo_overlap !== undefined ? `${Math.round(a.metrics.photo_overlap * 100)}%` : "—"],
    ["Colour distance", a.metrics.colour_difference !== undefined ? String(a.metrics.colour_difference) : "—"],
    ["Triangles", a.web_triangles?.toLocaleString() ?? "—"],
    ["File", a.web_size_bytes ? formatBytes(a.web_size_bytes) : "—"],
    ["Turned", `${(a.auto_yaw_deg + a.yaw_deg) % 360}°`],
  ];
  return (
    <Group gap="md">
      {rows.map(([k, v]) => <div key={k}><Text size="xs" c="dimmed">{k}</Text><Text size="sm" fw={600} className="numeric">{v}</Text></div>)}
    </Group>
  );
}

/** The set as the app will place it, while one of its pieces is looked at. */
function WholeSet({ productId }: { productId: number }) {
  const [open, setOpen] = useState(false);
  const set = useQuery({ queryKey: ["set", productId], queryFn: () => api.set(productId), enabled: open });
  return (
    <>
      <Button variant="default" onClick={() => setOpen(true)}>See the whole set</Button>
      <Modal opened={open} onClose={() => setOpen(false)} size="xl" centered title="The set as the app places it">
        {set.isPending && <Skeleton h={440} />}
        {set.data?.placed && <LazySetStage placed={set.data.placed} height={440} />}
        {set.data && !set.data.placed && <Text size="sm">{set.data.pieces.length ? "A piece has no size yet: the app cannot place the set." : "Its pieces are not written down yet: add them on the product's page."}</Text>}
        <Button mt="sm" variant="subtle" component={Link} to={`/products/${productId}?tab=${set.data?.pieces.length ? "set" : "details"}`}>To its pieces</Button>
      </Modal>
    </>
  );
}

export default function ReviewPage() {
  const { productId } = useParams();
  const [search] = useSearchParams();
  const onlyPictures = search.get("only") === "pictures";
  const only = productId ? Number(productId) : null;
  const onlyPiece = search.get("piece");
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const list = useQuery({
    queryKey: ["review", only, onlyPiece],
    queryFn: () => (only ? api.reviewOne(only, onlyPiece) : api.reviewList(false)),
    refetchInterval: 15_000,
  });
  const items = useMemo(() => (list.data?.items ?? []).filter((i) => !onlyPictures || i.step.stage !== "generated"), [list.data, onlyPictures]);
  const reasons = Object.entries(list.data?.reject_reasons ?? {});

  const [currentId, setCurrentId] = useState<string | null>(null); // a product, or one piece of a set
  // by id, never by place: the order changes whenever a model is checked again
  const [candidateId, setCandidateId] = useState<string | null>(null);
  const [left, setLeft] = useState<{ id: string; at: number } | null>(null);
  const [compare, setCompare] = useState(false);
  const [frontOf, setFrontOf] = useState<string | null>(null);
  const [box, setBox] = useState(true);
  const [asPhoto, setAsPhoto] = useState(false); // the 3D view from where the photo was taken
  const [side, setSide] = useState<"photo" | "cutout">("cutout");
  const [version, setVersion] = useState<"app" | "original">("app"); // the file the app loads, or the model as generated
  const [beside, setBeside] = useState<string | null>(null); // another try, next to this one
  const [asking, setAsking] = useState<{ stretchOk: boolean } | null>(null); // "Approve anyway?"
  const [rejecting, setRejecting] = useState(false);
  const [note, setNote] = useState("");
  const [editing, setEditing] = useState(false);
  const [help, setHelp] = useState(false);
  const [dressing, setDressing] = useState<{ base: string; overlay: string | null } | null>(null); // bedding being chosen
  const heading = useRef<HTMLHeadingElement>(null);

  const index = items.findIndex((i) => idOf(i) === currentId);
  // A model that was turned leaves the list until it is checked. The page stays on it: the next key must never act on
  // a product the reviewer has not looked at.
  // Just finished with: the list on screen is older than that, so it is not the first one again.
  const first = items.find((i) => idOf(i) !== left?.id || list.dataUpdatedAt !== left.at);
  const away = useQuery({
    queryKey: ["review", "one", currentId], // not ["review", null]: that is the list's own
    queryFn: () => { const [id, ...piece] = currentId!.split(" "); return api.reviewOne(Number(id), piece.join(" ") || null); },
    enabled: currentId !== null && list.isSuccess && index < 0,
    refetchInterval: 3_000,
  });
  const item: ReviewItem | undefined = items[index] ?? (currentId === null ? first : away.data?.items[0]);
  const checking = !!item?.candidates.some((c) => c.status === "received" || c.status === "checking");
  const asset = item?.candidates.find((c) => c.id === candidateId) ?? item?.candidates[0];
  const place = item && asset ? item.candidates.indexOf(asset) : 0;
  const picture = item?.pictures.find((p) => p.chosen) ?? item?.pictures[0];
  const open = (next: ReviewItem | undefined) => {
    setCurrentId(next ? idOf(next) : null);
    setCandidateId(null);
    setCompare(false);
    setBeside(null);
    setAsking(null);
    setRejecting(false);
    setNote("");
  };
  // Stay on this product and this candidate when the list is refreshed, whatever joined or moved.
  useEffect(() => {
    if (currentId === null && first) setCurrentId(idOf(first));
  }, [first, currentId]);
  useEffect(() => {
    if (candidateId === null && asset) setCandidateId(asset.id);
  }, [candidateId, asset]);

  // Checked: ask for the list now, not at its next turn.
  useEffect(() => {
    if (index < 0 && away.data && !checking) void queryClient.invalidateQueries({ queryKey: ["review", only, onlyPiece] });
  }, [index, away.data, checking, only, onlyPiece, queryClient]);

  const refresh = () => {
    for (const key of [["review"], ["flow"], ["home"], ["products"], ["product"], ["stats"], ["publish"], ["jobs"], ["tasks"], ["set"]]) {
      void queryClient.invalidateQueries({ queryKey: key });
    }
  };
  const act = useMutation({
    mutationFn: async ({ run }: { run: () => Promise<unknown>; done: string; leave?: boolean }) => run(),
    onSuccess: (_r, { done, leave }) => {
      notifications.show({ color: "teal", message: done, autoClose: 2000 });
      if (leave) {
        if (only) navigate("/review");
        if (item) setLeft({ id: idOf(item), at: list.dataUpdatedAt });
        open(items[index + 1] ?? items[index - 1]);
        heading.current?.focus();
      }
      refresh();
    },
    onError: (e) => {
      notifications.show({ color: "red", title: "Not done", message: (e as Error).message });
      refresh();
    },
  });

  const canApprove = asset?.status === "in_review";
  // confirmed for this model as it stands now: turning or checking it again asks anew
  const standing = asset ? `${asset.id} ${asset.checked_at}` : null;
  const frontOk = standing !== null && frontOf === standing;
  const fromAi = !!item?.pictures.find((p) => p.id === asset?.picture_id)?.problems.some((t) => t.includes("AI")) && !!item?.pictures.find((p) => p.id === asset?.picture_id)?.ai_mark;
  const approve = (stretchOk: boolean, sure = false) => {
    if (!asset || !canApprove) return;
    if (!frontOk) {
      notifications.show({ color: "orange", message: "Does its front face the pink “front” label? Confirm that first (F), or turn it (T, Y)." });
      return;
    }
    if (!sure && (asset.notes.length > 0 || fromAi)) {
      setAsking({ stretchOk }); // the notes are shown once; the server keeps who approved it with them
      return;
    }
    setAsking(null);
    act.mutate({ run: () => api.review(asset.id, "approve", { stretch_ok: stretchOk, front_ok: true, notes_ok: sure, product_ok: sure && fromAi }), done: "Approved", leave: true });
  };
  const reject = (reason: string) => {
    if (!asset || !item) return;
    // the other candidates of this try stay: the next best one is shown
    const others = item.candidates.some((c) => c.id !== asset.id && c.status === "in_review");
    act.mutate({ run: () => api.review(asset.id, "reject", { reason, note: note || undefined }), done: "Sent back", leave: !others });
    setRejecting(false);
    setCandidateId(null);
  };
  const turn = (degrees: number) => asset && act.mutate({ run: () => api.turn(asset.id, degrees), done: `Turned ${degrees}°; it is checked again` });
  const regenerate = () =>
    item && act.mutate({ run: () => api.regenerate(item.product.id, { picture_id: picture?.id, piece: item.piece ?? undefined }), done: item.is_flat ? "Built again" : picture?.cutout_url ? "A new job is queued" : "Removing the background first, about 35 seconds", leave: !item.is_flat });

  const keys = (e: KeyboardEvent) => {
    const typing = e.target instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
    // Enter on a focused button belongs to that button
    const onButton = e.key === "Enter" && e.target instanceof HTMLElement && /^(BUTTON|A)$/.test(e.target.tagName);
    const action = actionFor(e.key, {
      choosingReason: rejecting, comparing: compare, needsStretchLook: !!asset?.needs_stretch_look && canApprove,
      busy: (typing && e.key !== "Escape") || onButton || editing || help || !!asking || act.isPending || !item,
    }, e.ctrlKey || e.metaKey || e.altKey);
    if (!action) return;
    e.preventDefault();
    switch (action.do) {
      case "approve": approve(false); break;
      case "front": if (canApprove) setFrontOf(frontOk ? null : standing); break;
      case "confirmStretch": approve(true); break;
      case "rejectMenu": if (asset) setRejecting(true); break;
      case "reason": if (reasons[action.index]) reject(reasons[action.index][0]); break;
      case "turn": turn(90); break;
      case "turnAround": turn(180); break;
      case "regenerate": regenerate(); break;
      case "compare": if (asset?.metrics.correction) setCompare(asset.needs_stretch_look && e.key.toLowerCase() === "a" ? true : !compare); break;
      case "box": setBox(!box); break;
      case "photoAngle": setAsPhoto(!asPhoto); break;
      case "photo": setSide(side === "photo" ? "cutout" : "photo"); break;
      case "cutout": if (picture?.cutout_url) setEditing(true); break;
      case "help": setHelp(true); break;
      case "close": setRejecting(false); setCompare(false); break;
      case "next": open(items[Math.min(items.length - 1, index + 1)]); break;
      case "previous": open(items[Math.max(0, index - 1)]); break;
      case "nextCandidate": setCandidateId(item?.candidates[place + 1]?.id ?? candidateId); break;
      case "previousCandidate": setCandidateId(item?.candidates[place - 1]?.id ?? candidateId); break;
    }
  };
  const latest = useRef(keys);
  latest.current = keys;
  useEffect(() => {
    const listener = (e: KeyboardEvent) => latest.current(e);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, []);

  if (list.isPending) return <Skeleton h={500} />;
  if (list.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(list.error as Error).message}</Alert>;
  if (!item && away.isPending && currentId !== null) return <Skeleton h={500} />;
  if (!item) {
    return (
      <Stack align="flex-start">
        <Title order={2}>Nothing to review</Title>
        <Text c="dimmed">New models appear here as soon as they are checked.</Text>
        <Button component={Link} to="/home" variant="default">Home</Button>
      </Stack>
    );
  }

  const p = item.product;
  const url = version === "app" ? asset?.web_file_url ?? asset?.file_url : asset?.file_url;
  const other = item.candidates.find((c) => c.id === beside && c.id !== asset?.id);
  return (
    <Stack gap="sm">
      <Group justify="space-between" align="flex-start">
        <div>
          <Title order={3} ref={heading} tabIndex={-1}><Anchor component={Link} to={`/products/${p.id}`} inherit c="inherit">{p.title}</Anchor></Title>
          <Text size="sm" c="dimmed">
            {formatSize(p.dimensions)} · {formatPrice(p.price, p.currency)}{p.material && ` · ${p.material}`}{p.color && ` · ${p.color}`} ·{" "}
            <Anchor href={p.product_url} target="_blank" rel="noopener noreferrer" size="sm">store page</Anchor>
          </Text>
        </div>
        <Group gap="xs">
          {only ? <Button component={Link} to="/review" size="xs" variant="default">All to review</Button> : (
            <>
              <Button size="xs" variant="default" disabled={index <= 0} onClick={() => open(items[index - 1])}>Previous</Button>
              <Text size="sm" className="numeric">{index < 0 ? (checking ? "Being checked" : "No longer in the list") : `${index + 1} of ${items.length}`}</Text>
              <Button size="xs" variant="default" disabled={index >= items.length - 1} onClick={() => open(items[index + 1])}>Next</Button>
            </>
          )}
          <Button size="xs" variant="subtle" leftSection={<IconKeyboard size={16} aria-hidden />} onClick={() => setHelp(true)}>Keys</Button>
        </Group>
      </Group>
      {item.step.blocker && <Alert color="orange" p="xs" icon={<IconAlertTriangle aria-hidden />}>{item.step.blocker} <b>{item.step.action}.</b></Alert>}

      <div className="review-grid">
        <Stack gap="xs">
          <SegmentedControl size="xs" value={side} onChange={(v) => setSide(v as "photo" | "cutout")}
            data={[{ value: "cutout", label: "Cut-out" }, { value: "photo", label: "Photo" }]} />
          <div className={`photo ${side === "cutout" ? "checker" : ""}`}>
            {picture ? (
              <img alt={side === "cutout" ? "The product cut out of the photo" : "The store's photo"}
                src={small((side === "cutout" ? picture.cutout_url : null) ?? picture.original_url, 1200) ?? sizedImage(picture.source_url, 800) ?? ""} />
            ) : <Text p="md" size="sm" c="dimmed">No picture yet.</Text>}
          </div>
          {picture?.ai_mark && (
            <Badge color="orange" variant="light">{picture.ai_mark === "named" ? "Made by an AI" : "Probably made by an AI"}</Badge>
          )}
          {picture && picture.problems.length > 0 && <Text size="sm" c="orange">{picture.problems.join(" ")}</Text>}
          <Group gap="xs">
            <Button size="xs" variant="default" disabled={!picture?.cutout_url} onClick={() => setEditing(true)}>Correct the cut-out</Button>
            {picture?.cutout_url && picture.problems.length > 0 && !picture.asks_about_set && (
              <Button size="xs" color="teal" loading={act.isPending}
                onClick={() => act.mutate({ run: () => api.acceptPicture(picture.id), done: "Picture accepted", leave: !asset })}>
                It shows this product and the cut-out is good
              </Button>
            )}
            {picture?.cutout_url && picture.asks_about_set && SET_ANSWERS.map(([answer, label]) => (
              <Button key={answer} size="xs" color="teal" loading={act.isPending}
                onClick={() => act.mutate({ run: () => api.acceptPicture(picture.id, answer), done: "Picture accepted", leave: !asset })}>
                {label}
              </Button>
            ))}
          </Group>
          <Group gap={6} role="group" aria-label="The product's pictures, best first">
            {item.pictures.map((x) => (
              <Tooltip key={x.id} label={x.error ?? `${x.ai_mark ? "AI picture. " : ""}Score ${x.score ?? 0}${x.cutout_url ? "" : "; cut out on the next run"}`}>
                <button type="button" className="thumb-button" aria-pressed={x.chosen} disabled={!!x.error || act.isPending}
                  aria-label={`Use this picture (score ${x.score ?? 0})`}
                  onClick={() => !x.chosen && act.mutate({ run: () => api.choosePicture(x.id), done: "Picture chosen. Regenerate to use it." })}>
                  <img src={small(x.cutout_url, 128) ?? sizedImage(x.source_url, 128) ?? ""} alt="" loading="lazy" />
                </button>
              </Tooltip>
            ))}
          </Group>
        </Stack>

        <Stack gap="xs">
          {asset && url && !compare && (
            <Group gap="xs" justify="space-between">
              <SegmentedControl size="xs" value={version} onChange={(v) => setVersion(v as "app" | "original")} aria-label="Which file"
                data={[{ value: "app", label: "App version" }, { value: "original", label: "Original" }]} />
              {asset.metrics.web_colours && <Text size="xs" c="dimmed">Colours differ by {asset.metrics.web_colours.mean} (1 is just visible)</Text>}
            </Group>
          )}
          {asset && !asset.web_is_current && !checking && (
            <Alert color="orange" p="xs" icon={<IconAlertTriangle aria-hidden />}>
              <Group justify="space-between" gap="xs"><Text size="sm" style={{ flex: "1 1 220px" }}>{asset.web_file_url ? "An older tool made the app version: its colours may be wrong." : "There is no app version yet."}</Text>
                <Button size="xs" loading={act.isPending} onClick={() => act.mutate({ run: () => api.remakeLight([asset.id]), done: "Making the app version again, about 16 seconds" })}>Make the app version again</Button></Group>
            </Alert>
          )}
          {!asset || !url ? (
            <Paper withBorder p="xl"><Text c="dimmed">No model yet. Put the picture right first; the model is made from it.</Text></Paper>
          ) : compare && asset.metrics.correction ? (
            <Group grow gap="xs" align="flex-start">
              <div>
                <LazyModelStage url={url} undo={asset.metrics.correction} showBox={false} height={440} label="The shape as it was generated" />
                <Text size="xs" ta="center">As generated</Text>
              </div>
              <div>
                <LazyModelStage url={url} showBox={false} height={440} label="The shape fitted to the listed size" />
                <Text size="xs" ta="center">Fitted to the listed size (×{asset.distortion?.toFixed(3)})</Text>
              </div>
            </Group>
          ) : other ? (
            <div className="side-by-side">
              {[asset, other].map((c) => (
                <div key={c.id}>
                  <LazyModelStage url={(version === "app" ? c.web_file_url : null) ?? c.file_url} target={c.target_dimensions_cm} showBox={box} height={360} label={`Try ${c.candidate + 1}`} />
                  <Group justify="center" gap="xs" mt={4}><Text size="xs">{tryName(c)} · score {c.metrics.score ?? 0}</Text>{c.id !== asset.id && <Button size="compact-xs" variant="light" onClick={() => { setCandidateId(c.id); setBeside(asset.id); }}>Take this one</Button>}</Group>
                </div>
              ))}
            </div>
          ) : (
            <LazyModelStage url={dressing?.base ?? url} overlay={dressing?.overlay} target={asset.target_dimensions_cm} showBox={box && !asPhoto} height={440} from={asPhoto ? asset.photo_match : null} />
          )}
          {asset?.photo_match && !compare && (
            <Checkbox size="xs" label="See it from the photo's angle" checked={asPhoto} onChange={(e) => setAsPhoto(e.currentTarget.checked)} />
          )}
          {asset && !checking && (
            <PhotoComparison asset={asset} busy={act.isPending}
              onUse={(use) => act.mutate({ run: () => api.usePaint(asset.id, use), done: "Its colours are changed; it is checked again" })} />
          )}
          {item.candidates.length > 1 && (
            <Group gap="xs" role="group" aria-label="Candidates, best first">
              {item.candidates.map((c) => (
                <Button key={c.id} size="compact-sm" variant={c.id === asset?.id ? "filled" : "default"} aria-pressed={c.id === asset?.id}
                  color={c.status === "needs_correction" || c.status === "rejected" ? "orange" : undefined} onClick={() => setCandidateId(c.id)}>
                  {tryName(c)} · {c.metrics.score ?? 0}
                </Button>
              ))}
              {!compare && <Select size="xs" w={190} clearable placeholder="Put another try beside it" aria-label="Another try beside it" value={other?.id ?? null} onChange={setBeside}
                data={item.candidates.filter((c) => c.id !== asset?.id).map((c) => ({ value: c.id, label: tryName(c) }))} />}
            </Group>
          )}
          {asset && <Numbers a={asset} />}
          {asset && <Text size="xs" c="dimmed">In the app's own light. {version === "original" ? "This is the model as it was generated, fitted to the listed size." : asset.shown_as_a_box ? "The app will show a box: this file keeps the model's own proportions." : asset.web_file_url ? "This is the file the app will load." : ""}</Text>}
        </Stack>

        <Stack gap="sm">
          {asset && (
            <>
              <Group gap="xs">
                <Badge variant="light" size="lg" color={ASSET_STATUS[asset.status]?.color}>{ASSET_STATUS[asset.status]?.label}</Badge>
                {asset.engine && <Badge variant="outline" color="gray">{asset.uploaded_by ? `uploaded by ${asset.uploaded_by}` : asset.engine}</Badge>}
              </Group>
              <Checks checks={asset.checks} />
              {asset.photo_match?.elsewhere != null && !checking && (
                <Button color="orange" variant="light" leftSection={<IconRotateClockwise size={16} aria-hidden />} disabled={act.isPending} onClick={() => turn(Math.abs(asset.photo_match!.elsewhere!) > 120 ? 180 : 90)}>
                  {Math.abs(asset.photo_match.elsewhere) > 120 ? "Turn it around" : "Turn it"}
                </Button>
              )}
              {asset.needs_stretch_look && canApprove && !compare && (
                <Button color="orange" variant="light" onClick={() => setCompare(true)}>Compare both shapes first</Button>
              )}
              {canApprove && (
                <Checkbox label="Its front faces the pink “front” label" description="Size alone cannot tell the front from the back. Wrong way round: turn it."
                  checked={frontOk} onChange={(e) => setFrontOf(e.currentTarget.checked ? standing : null)} />
              )}
              {canApprove && (!asset.needs_stretch_look || compare) && (
                <Button color="teal" size="md" leftSection={<IconCheck size={18} aria-hidden />} loading={act.isPending} disabled={!frontOk}
                  onClick={() => approve(asset.needs_stretch_look)}>
                  {asset.needs_stretch_look ? "The stretch is fine: approve" : "Approve"}
                </Button>
              )}
              {canApprove && <List size="xs" c="dimmed" spacing={2}>{APPROVING_MEANS.map((m) => <List.Item key={m}>{m}</List.Item>)}</List>}
              <Group gap="xs">
                {["in_review", "needs_correction", "approved", "stale"].includes(asset.status) && (
                  <Button variant="light" color="red" leftSection={<IconX size={16} aria-hidden />} onClick={() => setRejecting(true)}>Send back</Button>
                )}
                <Button variant="default" leftSection={<IconRotateClockwise size={16} aria-hidden />} disabled={act.isPending} onClick={() => turn(90)}>Turn</Button>
                <Button variant="default" component="a" href={asset.file_url} download leftSection={<IconDownload size={16} aria-hidden />}>GLB</Button>
                <Button variant="subtle" color="red" leftSection={<IconTrash size={16} aria-hidden />} disabled={act.isPending} onClick={() => act.mutate({ run: () => api.toBin("model", asset.id), done: "In the bin for 30 days", leave: item.candidates.length < 2 })}>Delete</Button>
              </Group>
              {/^bed_(single|double|king|bunk)$/.test(p.category?.slug ?? "") && !checking && asset.web_is_current && !asset.shown_as_a_box && !compare && (
                <DressBed key={asset.id} asset={asset} onPreview={setDressing} />
              )}
              {asset.approved_with && <Text size="xs" c="dimmed">Approved by {asset.approved_with.by} with {asset.approved_with.notes.length} note(s).</Text>}
            </>
          )}
          <Button variant="default" leftSection={<IconRefresh size={16} aria-hidden />} disabled={act.isPending || !picture} onClick={regenerate}>
            {item.is_flat ? "Build it again" : asset ? "Make it again" : "Make a model from this picture"}
          </Button>
          {item.piece ? <Button variant="subtle" component={Link} to={`/products/${p.id}?tab=set`}>Another way to this piece…</Button>
            : !item.is_flat && <Button variant="subtle" component={Link} to={`/generate/${p.id}`}>With other pictures…</Button>}
          {(item.piece || item.is_set) && <WholeSet productId={p.id} />}
          {p.review_reasons.length > 0 && p.review_reasons.map((r) => {
            const text = explainReason(r, p.id);
            return <Text key={r} size="xs" c="orange">{text.label}: {text.help}</Text>;
          })}
        </Stack>
      </div>

      <Modal opened={rejecting} onClose={() => setRejecting(false)} title="What is wrong with it?" centered>
        <Stack gap="xs">
          {reasons.map(([code, label], i) => (
            <Button key={code} variant="default" justify="flex-start" leftSection={<kbd>{i + 1}</kbd>} onClick={() => reject(code)}>{label}</Button>
          ))}
          <Textarea label="A note (optional)" value={note} onChange={(e) => setNote(e.currentTarget.value)} autosize minRows={1} />
        </Stack>
      </Modal>
      <Modal opened={!!asking && !!asset} onClose={() => setAsking(null)} title="Approve anyway?" centered>
        {asset && (
          <Stack>
            {fromAi && <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title="Is it exactly this product?">An AI made the picture this model comes from: it may show something nobody sells. Compare it with the store's page.</Alert>}
            {asset.notes.length > 0 && <List size="sm" spacing={6}>{asset.notes.map((n) => <List.Item key={n.code}>{n.message || n.label}</List.Item>)}</List>}
            <Group justify="flex-end"><Button variant="default" onClick={() => setAsking(null)} data-autofocus>Not yet</Button>
              <Button color="teal" loading={act.isPending} onClick={() => approve(asking!.stretchOk, true)}>{fromAi ? "Yes, exactly this product: approve" : "Approve anyway"}</Button></Group>
          </Stack>
        )}
      </Modal>
      <Modal opened={help} onClose={() => setHelp(false)} title="Keys" centered>
        <Stack gap={6}>{KEYS.map(([k, what]) => <Group key={k} gap="sm" wrap="nowrap"><kbd style={{ minWidth: 48, textAlign: "center" }}>{k}</kbd><Text size="sm">{what}</Text></Group>)}</Stack>
      </Modal>
      {editing && picture && (
        <CutoutEditor picture={picture} flat={item.is_flat} onClose={() => setEditing(false)}
          onSaved={() => { setEditing(false); notifications.show({ color: "teal", message: asset ? "Saved. Regenerate to use the new cut-out." : "Saved." }); refresh(); }} />
      )}
    </Stack>
  );
}
