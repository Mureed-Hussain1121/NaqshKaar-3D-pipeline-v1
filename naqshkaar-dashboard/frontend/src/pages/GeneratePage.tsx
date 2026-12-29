// Make a 3D model: a product, one to four of its pictures, how good and how many tries. A picture with a background gets
// it removed first. Everything that affects the result is said before a GPU spends ten minutes on it.
import {
  Accordion, Alert, Badge, Button, Card, Center, Grid, Group, NumberInput, ScrollArea, SegmentedControl, Select, SimpleGrid, Skeleton, Stack, Text,
  Textarea, TextInput, Title, UnstyledButton,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api";
import { ConfidenceBadge, Status3DBadge } from "../components/Badges";
import JobCard from "../components/JobCard";
import ProductThumb from "../components/ProductThumb";
import { duration, formatSize, isActiveJob, sizedImage, small } from "../format";
import { IconAlertTriangle, IconCube, IconInfoCircle, IconPlayerPlay, IconSearch } from "../icons";
import type { Engine, Made, Picture, ProductDetail, Quality } from "../types";
import { useAct } from "../work";

const FLAT = new Set(["rug", "mirror", "wall_art"]);
const MOST = 4;

export default function GeneratePage() {
  const { productId } = useParams();
  const selected = productId ? Number(productId) : null;
  return (
    <Grid gutter="lg">
      <Grid.Col span={{ base: 12, md: 4, lg: 3 }} visibleFrom={selected === null ? undefined : "md"}><ProductPicker selected={selected} /></Grid.Col>
      <Grid.Col span={{ base: 12, md: 8, lg: 9 }}>
        {selected === null ? (
          <Center mih={300}><Stack align="center" gap="xs">
            <IconCube size={48} stroke={1.2} color="var(--mantine-color-dimmed)" aria-hidden />
            <Title order={3}>Choose a product</Title>
            <Text c="dimmed" size="sm" ta="center">Products without a model are listed first.</Text>
          </Stack></Center>
        ) : <Workspace productId={selected} />}
      </Grid.Col>
    </Grid>
  );
}

function ProductPicker({ selected }: { selected: number | null }) {
  const navigate = useNavigate();
  const [filter, setFilter] = useState("none");
  const [search, setSearch] = useState("");
  const [debounced] = useDebouncedValue(search, 300);
  const products = useQuery({
    queryKey: ["products", "picker", filter, debounced],
    queryFn: () => api.products({ search: debounced, status_3d: ["all", "list"].includes(filter) ? null : filter, selected: filter === "list", limit: 200 }),
  });
  const items = products.data?.items ?? [];
  return (
    <Stack gap="sm">
      <Title order={3}>Products</Title>
      <TextInput placeholder="Search products" aria-label="Search products" leftSection={<IconSearch size={16} aria-hidden />} value={search} onChange={(e) => setSearch(e.currentTarget.value)} />
      <Select size="xs" aria-label="Which products" value={filter} onChange={(v) => setFilter(v ?? "none")} allowDeselect={false}
        data={[{ value: "none", label: "Without a model" }, { value: "list", label: "On the working list" }, { value: "failed", label: "Whose job failed" }, { value: "model_ready", label: "To review" }, { value: "all", label: "All" }]} />
      <ScrollArea.Autosize mah="calc(100vh - 250px)" type="auto">
        <Stack gap={4}>
          {products.isPending && Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} h={58} />)}
          {items.map((p) => (
            <UnstyledButton key={p.id} onClick={() => navigate(`/generate/${p.id}`)} aria-current={p.id === selected ? "true" : undefined} p={6}
              style={{ borderRadius: 8, background: p.id === selected ? "var(--mantine-primary-color-light)" : undefined }}>
              <Group gap="sm" wrap="nowrap">
                <ProductThumb url={p.primary_image_url} size={44} alt="" />
                <Stack gap={2} style={{ minWidth: 0, flex: 1 }}>
                  <Text size="sm" fw={600} truncate>{p.title}</Text>
                  <Group gap={6} wrap="nowrap"><Status3DBadge status={p.status_3d} /><Text size="xs" c="dimmed" truncate className="numeric">{formatSize(p.dimensions)}</Text></Group>
                </Stack>
              </Group>
            </UnstyledButton>
          ))}
          {products.data && items.length === 0 && <Text size="sm" c="dimmed" p="sm">No products here.</Text>}
        </Stack>
      </ScrollArea.Autosize>
    </Stack>
  );
}

function Workspace({ productId }: { productId: number }) {
  const product = useQuery({
    queryKey: ["product", productId], queryFn: () => api.product(productId),
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => isActiveJob(j.status)) ? 3_000 : false),
  });
  const engines = useQuery({ queryKey: ["engines"], queryFn: api.engines, refetchInterval: 15_000 });
  const pictures = useQuery({ queryKey: ["pictures", productId], queryFn: () => api.pictures(productId) });
  if (product.isPending || engines.isPending || pictures.isPending) return <Skeleton h={500} />;
  const error = product.error ?? engines.error ?? pictures.error;
  if (error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(error as Error).message}</Alert>;
  return <Body key={productId} p={product.data!} engines={(engines.data ?? []).filter((e) => e.is_enabled)} pictures={pictures.data ?? []} />;
}

const bestEngine = (engines: Engine[]) =>
  (engines.find((e) => e.code === "trellis2") ?? engines.find((e) => e.code !== "mock") ?? engines[0])?.code ?? null;

function Body({ p, engines, pictures }: { p: ProductDetail; engines: Engine[]; pictures: Picture[] }) {
  const act = useAct();
  const navigate = useNavigate();
  const usable = pictures.filter((x) => !x.error && x.mark !== "not_this");
  const main = usable.find((x) => x.mark === "main") ?? usable[0];
  const [picked, setPicked] = useState<number[]>(main ? [main.id] : []);
  const [quality, setQuality] = useState<Quality>("normal");
  const [tries, setTries] = useState("2");
  const [engineCode, setEngineCode] = useState<string | null>(() => bestEngine(engines));
  const [paramsText, setParamsText] = useState("");
  const [priority, setPriority] = useState<number | string>(10);
  const [way, setWay] = useState<string | null>(null);
  const settings = useQuery({ queryKey: ["settings"], queryFn: api.settings, staleTime: 60_000 });
  const times = useQuery({ queryKey: ["job-times"], queryFn: api.jobTimes, staleTime: 60_000 });
  const engine = engines.find((e) => e.code === engineCode) ?? null;
  const flat = FLAT.has(p.category?.slug ?? "");

  const params = useMemo(() => {
    if (!paramsText.trim()) return { value: {} as Record<string, unknown>, error: null };
    try {
      const value = JSON.parse(paramsText) as unknown;
      if (typeof value !== "object" || value === null || Array.isArray(value)) return { value: null, error: "Write a JSON object, like {\"seed\": 7}" };
      return { value: value as Record<string, unknown>, error: null };
    } catch (e) {
      return { value: null, error: `Not valid JSON: ${(e as Error).message}` };
    }
  }, [paramsText]);

  const toggle = (id: number) => {
    if (flat) return setPicked([id]);
    setPicked((old) => (old.includes(id) ? old.filter((x) => x !== id) : old.length < MOST ? [...old, id] : old));
  };
  const several = !flat && picked.length > 1;
  const oneOnly = !!engine && engine.max_input_images === 1;
  const howSeveral = way ?? settings.data?.several_pictures ?? "cycle";
  const uncut = usable.filter((x) => picked.includes(x.id) && !x.cutout_url).length;
  const known = times.data?.items.find((t) => t.engine === engineCode && t.quality === quality);
  const seconds = known ? known.seconds * Number(tries) : null;
  const noSize = p.dimensions.width_cm === null || p.dimensions.depth_cm === null || p.dimensions.height_cm === null;
  const blocked = !p.is_active ? "The store no longer lists this product." : !engine ? "Choose an engine." : picked.length === 0 ? "Choose a picture." : params.error ? "The raw settings are not right." : null;

  const make = () =>
    act.mutate({
      run: () => api.createJob({
        product_id: p.id, engine: engine!.code, picture_ids: picked, candidates: Number(tries), quality,
        params: { ...(several && oneOnly ? { several_pictures: howSeveral } : {}), ...(params.value ?? {}) }, priority: Number(priority) || 0,
      }),
      done: flat ? "Built from its size and photo" : uncut ? "Removing the background first, about 35 seconds" : "In the queue for the GPU computer",
      then: (made: Made) => { if (made.asset_id) navigate(`/review/${p.id}`); },
    });

  return (
    <Stack gap="lg">
      <Card withBorder padding="md">
        <Group justify="space-between" align="flex-start">
          <Group wrap="nowrap" align="flex-start" style={{ minWidth: 0, flex: "1 1 260px" }}>
            <ProductThumb url={p.primary_image_url} size={64} alt={p.title} />
            <Stack gap={4} style={{ minWidth: 0 }}>
              <Title order={3} lineClamp={2}>{p.title}</Title>
              <Group gap={6}><Text size="sm" className="numeric">{formatSize(p.dimensions)}</Text><ConfidenceBadge confidence={p.dimensions.confidence} source={p.dimensions.source} /><Status3DBadge status={p.status_3d} /></Group>
            </Stack>
          </Group>
          <Button component={Link} to={`/products/${p.id}`} variant="default" size="xs">Open the product</Button>
        </Group>
      </Card>

      {(noSize || p.dimensions.confidence === "low") && (
        <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title={noSize ? "It has no complete size" : "Its size is only an estimate"}>
          The model is fitted to the size. Set the real one <Link to={`/products/${p.id}`}>on its page</Link> first.
        </Alert>
      )}

      <Stack gap="xs">
        <Group justify="space-between" align="baseline"><Title order={4}>Pictures</Title><Text size="sm" aria-live="polite">{picked.length} of up to {flat ? 1 : MOST}</Text></Group>
        <Text size="sm" c="dimmed">
          {flat ? "Straight from the front, the whole of it." : "The first is the main one: the product whole, from the front corner. Add others only when they show the same product in the same colour, from other sides. No room, no people."}
        </Text>
        {usable.length === 0 ? (
          <Alert color="orange" icon={<IconInfoCircle aria-hidden />}>
            <Group justify="space-between"><Text size="sm">No pictures are here yet.</Text>
              <Group gap="xs">{!p.own && <Button size="xs" loading={act.isPending} onClick={() => act.mutate({ run: () => api.fetchPictures(p.id), done: "Fetching the store's pictures" })}>Fetch the store's</Button>}
                <Button size="xs" variant="default" component={Link} to={`/products/${p.id}?tab=pictures`}>Bring your own</Button></Group></Group>
          </Alert>
        ) : (
          <SimpleGrid cols={{ base: 3, sm: 4, lg: 6 }} spacing="sm">
            {usable.map((x, i) => {
              const order = picked.indexOf(x.id);
              return (
                <Stack key={x.id} gap={4}>
                  <div style={{ position: "relative" }}>
                    <button type="button" className={`picture-option ${x.cutout_url ? "checker" : ""}`} aria-pressed={order >= 0} disabled={order < 0 && !flat && picked.length >= MOST} onClick={() => toggle(x.id)}
                      aria-label={`Picture ${i + 1}${x.mark === "main" ? ", main" : ""}${order >= 0 ? `, chosen as number ${order + 1}` : ""}`}>
                      <img src={small(x.cutout_url ?? x.original_url, 400) ?? sizedImage(x.source_url, 360) ?? undefined} alt="" loading="lazy" referrerPolicy="no-referrer" />
                      {order >= 0 && <span className="picture-order" aria-hidden>{order + 1}</span>}
                    </button>
                  </div>
                  <Text size="xs" ta="center" c="dimmed">{x.mark === "main" ? "Main" : x.mark === "side" ? "Other side" : ""}{x.ai_mark ? " AI picture" : ""}</Text>
                </Stack>
              );
            })}
          </SimpleGrid>
        )}
        {usable.filter((x) => picked.includes(x.id)).flatMap((x) => x.problems).filter((t, i, all) => all.indexOf(t) === i && t !== "No cut-out yet.").map((t) => <Text key={t} size="sm" c="orange">{t}</Text>)}
      </Stack>

      {!flat && (
        <Group align="flex-start" gap="xl">
          <Stack gap={4}><Text size="sm" fw={600}>Quality</Text>
            <SegmentedControl value={quality} onChange={(v) => setQuality(v as Quality)} aria-label="Quality" data={[{ value: "fast", label: "Fast" }, { value: "normal", label: "Normal" }, { value: "best", label: "Best" }]} /></Stack>
          <Stack gap={4}><Text size="sm" fw={600}>Tries</Text>
            <SegmentedControl value={tries} onChange={setTries} aria-label="Tries" data={["1", "2", "3", "4"]} /></Stack>
          {several && oneOnly && (
            <Stack gap={4}><Text size="sm" fw={600}>Several pictures</Text>
              <SegmentedControl value={howSeveral} onChange={setWay} aria-label="How several pictures are used" data={[{ value: "cycle", label: "In turn" }, { value: "route", label: "Best view for each part" }]} />
              <Text size="xs" c="dimmed">Both are new: compare the result with one picture.</Text></Stack>
          )}
        </Group>
      )}

      <Accordion variant="contained" radius="md">
        <Accordion.Item value="more"><Accordion.Control>More</Accordion.Control>
          <Accordion.Panel><Stack gap="sm">
            <Select label="Engine" value={engineCode} onChange={setEngineCode} allowDeselect={false} data={engines.map((e) => ({ value: e.code, label: `${e.display_name}${e.online_workers ? " (online)" : ""}` }))} description={engine?.notes} />
            <Textarea label="Raw settings (JSON)" description={`They win over the quality. The engine's own: ${JSON.stringify(engine?.default_params ?? {})}`} autosize minRows={2} ff="monospace" value={paramsText} onChange={(e) => setParamsText(e.currentTarget.value)} error={params.error} placeholder={'{"seed": 7}'} />
            <NumberInput label="Priority" description="Higher runs first" min={-100} max={100} value={priority} onChange={setPriority} w={160} />
          </Stack></Accordion.Panel>
        </Accordion.Item>
      </Accordion>

      <Group>
        <Button size="md" leftSection={<IconPlayerPlay size={18} aria-hidden />} onClick={make} loading={act.isPending} disabled={!!blocked}>{flat ? "Build it" : "Make the model"}</Button>
        <Text size="sm" c="dimmed" style={{ flex: "1 1 200px" }}>
          {blocked ?? [
            !flat && uncut > 0 && `The background is removed first, about ${35 * uncut} seconds.`,
            !flat && (seconds ? `Then about ${duration(seconds)}, from ${known!.jobs} finished job(s).` : "How long it takes is not known yet for this quality."),
            !flat && engine?.online_workers === 0 && "The GPU computer is offline: the job waits for it.",
          ].filter(Boolean).join(" ")}
        </Text>
      </Group>

      {p.assets.some((a) => a.status === "in_review") && (
        <Alert color="teal" icon={<IconInfoCircle aria-hidden />}><Group justify="space-between"><Text size="sm">A model of this product waits for you.</Text><Button size="xs" component={Link} to={`/review/${p.id}`}>Review it</Button></Group></Alert>
      )}
      {p.jobs.length > 0 && <Stack gap="xs"><Group gap="xs"><Title order={4}>Jobs</Title><Badge variant="light" color="gray">{p.jobs.length}</Badge></Group>{p.jobs.slice(0, 5).map((job) => <JobCard key={job.id} job={job} />)}</Stack>}
    </Stack>
  );
}
