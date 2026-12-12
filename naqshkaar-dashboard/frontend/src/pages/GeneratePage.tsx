// Pick a product, an engine and pictures, then queue a generation job and watch it.
// The choices adapt to the engine (TRELLIS.2 takes ONE picture: choosing works like a radio button),
// and anything that affects the result (an estimated size, no worker online) is said BEFORE the job
// is queued, not after a GPU has spent ten minutes on it.
import {
  Accordion, ActionIcon, Alert, Anchor, Badge, Button, Card, Center, Grid, Group, Image, Modal,
  NumberInput, Radio, ScrollArea, SegmentedControl, SimpleGrid, Skeleton, Stack, Text, Textarea,
  TextInput, Title, UnstyledButton,
} from "@mantine/core";
import { useDebouncedValue } from "@mantine/hooks";
import { notifications } from "@mantine/notifications";
import {
  IconAlertTriangle, IconCube, IconDownload, IconExternalLink, IconInfoCircle, IconPlayerPlay,
  IconSearch, IconZoomIn,
} from "../icons";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";

import { api } from "../api";
import { CategoryLabel, ConfidenceBadge, Status3DBadge } from "../components/Badges";
import JobCard from "../components/JobCard";
import ModelViewer from "../components/LazyModelViewer";
import ProductDrawer from "../components/ProductDrawer";
import ProductThumb from "../components/ProductThumb";
import { explainReason, formatBytes, formatSize, isActiveJob, relativeTime, sizedImage } from "../format";
import type { Engine, ProductDetail } from "../types";

export default function GeneratePage() {
  const { productId } = useParams();
  const selected = productId ? Number(productId) : null;
  return (
    <Grid gutter="lg">
      <Grid.Col span={{ base: 12, md: 4, lg: 3 }}>
        <ProductPicker selected={selected} />
      </Grid.Col>
      <Grid.Col span={{ base: 12, md: 8, lg: 9 }}>
        {selected === null ? (
          <Center mih={400}>
            <Stack align="center" gap="xs">
              <IconCube size={48} stroke={1.2} color="var(--mantine-color-dimmed)" aria-hidden />
              <Title order={3}>Choose a product</Title>
              <Text c="dimmed" size="sm" maw={380} ta="center">
                Pick a product on the left. Products without a model are listed first.
              </Text>
            </Stack>
          </Center>
        ) : (
          <Workspace productId={selected} />
        )}
      </Grid.Col>
    </Grid>
  );
}

// ------------------------------------------------------------------------------ product list

function ProductPicker({ selected }: { selected: number | null }) {
  const navigate = useNavigate();
  const [filter, setFilter] = useState("none");
  const [search, setSearch] = useState("");
  const [debounced] = useDebouncedValue(search, 300);
  const products = useQuery({
    queryKey: ["products", "picker", filter, debounced],
    queryFn: () => api.products({
      search: debounced, status_3d: filter === "all" ? null : filter, sort: "title", limit: 200,
    }),
  });
  const items = products.data?.items ?? [];
  return (
    <Stack gap="sm">
      <Title order={3}>Products</Title>
      <TextInput
        placeholder="Search products"
        aria-label="Search products"
        leftSection={<IconSearch size={16} aria-hidden />}
        value={search}
        onChange={(e) => setSearch(e.currentTarget.value)}
      />
      <SegmentedControl
        size="xs"
        fullWidth
        value={filter}
        onChange={setFilter}
        aria-label="Which products to list"
        data={[
          { value: "none", label: "No model" },
          { value: "failed", label: "Failed" },
          { value: "model_ready", label: "Has model" },
          { value: "all", label: "All" },
        ]}
      />
      <ScrollArea.Autosize mah="calc(100vh - 250px)" type="auto">
        <Stack gap={4} role="list">
          {products.isPending && Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} h={58} />)}
          {items.map((p) => (
            <UnstyledButton
              key={p.id}
              role="listitem"
              onClick={() => navigate(`/generate/${p.id}`)}
              aria-current={p.id === selected ? "true" : undefined}
              p={6}
              style={{
                borderRadius: 8,
                background: p.id === selected ? "var(--mantine-primary-color-light)" : undefined,
              }}
            >
              <Group gap="sm" wrap="nowrap">
                <ProductThumb url={p.primary_image_url} size={44} alt={p.title} />
                <Stack gap={2} style={{ minWidth: 0, flex: 1 }}>
                  <Text size="sm" fw={600} truncate>{p.title}</Text>
                  <Group gap={6} wrap="nowrap">
                    <Status3DBadge status={p.status_3d} />
                    <Text size="xs" c="dimmed" truncate className="numeric">{formatSize(p.dimensions)}</Text>
                  </Group>
                </Stack>
              </Group>
            </UnstyledButton>
          ))}
          {products.data && items.length === 0 && (
            <Text size="sm" c="dimmed" p="sm">
              {filter === "none" ? "Every product has a model or a job. Choose “All” to see them." : "No products here."}
            </Text>
          )}
          {products.data && products.data.total > items.length && (
            <Text size="xs" c="dimmed" p="xs">Showing {items.length} of {products.data.total}. Search to narrow the list.</Text>
          )}
        </Stack>
      </ScrollArea.Autosize>
    </Stack>
  );
}

// ------------------------------------------------------------------------------ workspace

function Workspace({ productId }: { productId: number }) {
  const product = useQuery({
    queryKey: ["product", productId],
    queryFn: () => api.product(productId),
    refetchInterval: (q) => (q.state.data?.jobs.some((j) => isActiveJob(j.status)) ? 2_500 : false),
  });
  const engines = useQuery({ queryKey: ["engines"], queryFn: api.engines, refetchInterval: 10_000 });

  if (product.isPending || engines.isPending) return <Skeleton h={500} />;
  if (product.error) {
    return <Alert color="red" icon={<IconAlertTriangle aria-hidden />} title="Could not load the product">{(product.error as Error).message}</Alert>;
  }
  if (engines.error) {
    return <Alert color="red" icon={<IconAlertTriangle aria-hidden />} title="Could not load the engines">{(engines.error as Error).message}</Alert>;
  }
  const usable = (engines.data ?? []).filter((e) => e.is_enabled);
  return <WorkspaceBody key={productId} p={product.data!} engines={usable} />;
}

function defaultEngine(engines: Engine[]): string | null {
  const real = engines.filter((e) => e.code !== "mock");
  return (real.find((e) => e.online_workers > 0) ?? engines.find((e) => e.online_workers > 0) ?? real[0] ?? engines[0])?.code ?? null;
}

function WorkspaceBody({ p, engines }: { p: ProductDetail; engines: Engine[] }) {
  const queryClient = useQueryClient();
  const [engineCode, setEngineCode] = useState<string | null>(() => defaultEngine(engines));
  const engine = engines.find((e) => e.code === engineCode) ?? null;
  const primary = p.images.find((i) => i.is_primary) ?? p.images[0];
  const [picked, setPicked] = useState<number[]>(primary ? [primary.id] : []);
  const [limitNote, setLimitNote] = useState<string | null>(null);
  const [zoom, setZoom] = useState<string | null>(null);
  const [showDetails, setShowDetails] = useState(false);
  const [paramsText, setParamsText] = useState("");
  const [priority, setPriority] = useState<number | string>(0);

  useEffect(() => {
    setParamsText(engine ? JSON.stringify(engine.default_params, null, 2) : "");
    if (engine && picked.length > engine.max_input_images) {
      setPicked((old) => old.slice(0, engine.max_input_images));
      setLimitNote(`${engine.display_name} uses ${engine.max_input_images} picture${engine.max_input_images > 1 ? "s" : ""}; kept the first.`);
    } else {
      setLimitNote(null);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [engineCode]);

  const params = useMemo(() => {
    if (!paramsText.trim()) return { value: {} as Record<string, unknown>, error: null };
    try {
      const value = JSON.parse(paramsText);
      if (typeof value !== "object" || value === null || Array.isArray(value)) {
        return { value: null, error: "Settings must be a JSON object, like {\"seed\": 7}" };
      }
      return { value: value as Record<string, unknown>, error: null };
    } catch (e) {
      return { value: null, error: `Not valid JSON: ${(e as Error).message}` };
    }
  }, [paramsText]);

  const togglePicture = (id: number) => {
    if (!engine) return;
    setLimitNote(null);
    if (engine.max_input_images === 1) {
      setPicked([id]); // one picture: choosing another one switches to it
      return;
    }
    if (picked.includes(id)) {
      setPicked(picked.filter((x) => x !== id));
    } else if (picked.length >= engine.max_input_images) {
      setLimitNote(`${engine.display_name} uses at most ${engine.max_input_images} pictures. Remove one to choose another.`);
    } else {
      setPicked([...picked, id]);
    }
  };

  const create = useMutation({
    mutationFn: () =>
      api.createJob({
        product_id: p.id, engine: engine!.code, image_ids: picked,
        params: params.value ?? {}, priority: Number(priority) || 0,
      }),
    onSuccess: () => {
      notifications.show({
        color: "teal",
        title: "Job queued",
        message: engine && engine.online_workers > 0 ? "A worker will pick it up shortly." : "It will start when a worker connects.",
      });
      queryClient.invalidateQueries({ queryKey: ["product", p.id] });
      queryClient.invalidateQueries({ queryKey: ["products"] });
      queryClient.invalidateQueries({ queryKey: ["jobs"] });
      queryClient.invalidateQueries({ queryKey: ["stats"] });
    },
  });

  const sizeKnown = p.dimensions.width_cm !== null && p.dimensions.depth_cm !== null && p.dimensions.height_cm !== null;
  const sizeWarning = !sizeKnown
    ? "This product has no complete size. The model cannot be shown or checked at its real size."
    : p.dimensions.source === "category_default" || p.dimensions.confidence === "low"
      ? "This size is an estimate. The model will be scaled to it, so check it on the store page first."
      : null;
  const conflict = p.review_reasons.find((r) => r.startsWith("category_conflict:"));
  const blocked = !p.is_active
    ? "The store no longer lists this product."
    : !engine
      ? "Choose an engine."
      : picked.length === 0
        ? "Choose at least one picture."
        : params.error
          ? "Fix the advanced settings."
          : null;
  const latest = p.assets[0];

  return (
    <Stack gap="lg">
      <Card withBorder padding="md">
        <Group justify="space-between" wrap="nowrap" align="flex-start">
          <Group wrap="nowrap" align="flex-start" style={{ minWidth: 0 }}>
            <ProductThumb url={primary?.source_url ?? null} size={72} alt={p.title} />
            <Stack gap={4} style={{ minWidth: 0 }}>
              <Title order={3} lineClamp={2}>{p.title}</Title>
              <Group gap="sm">
                <CategoryLabel category={p.category} source={p.category_source} reasons={p.review_reasons} />
                <Group gap={6}>
                  <Text size="sm" className="numeric">{formatSize(p.dimensions)}</Text>
                  <ConfidenceBadge confidence={p.dimensions.confidence} source={p.dimensions.source} />
                </Group>
                <Status3DBadge status={p.status_3d} />
              </Group>
            </Stack>
          </Group>
          <Group gap="xs" wrap="nowrap">
            <Button variant="default" size="xs" onClick={() => setShowDetails(true)}>All details</Button>
            <Button component="a" href={p.product_url} target="_blank" rel="noreferrer" variant="subtle" size="xs" rightSection={<IconExternalLink size={14} aria-hidden />}>
              {p.store.name}
            </Button>
          </Group>
        </Group>
      </Card>

      {sizeWarning && (
        <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title="Check the size">{sizeWarning}</Alert>
      )}
      {conflict && (
        <Alert color="orange" icon={<IconAlertTriangle aria-hidden />} title="Check the category">
          {explainReason(conflict, p.id).help}
        </Alert>
      )}

      <Stack gap="xs">
        <Title order={4}>1. Engine</Title>
        <Radio.Group value={engineCode} onChange={setEngineCode} aria-label="Engine">
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm">
            {engines.map((e) => (
              <Radio.Card key={e.code} value={e.code} radius="md" p="sm" className="engine-card" data-checked={e.code === engineCode}>
                <Group wrap="nowrap" align="flex-start" gap="sm">
                  <Radio.Indicator mt={3} />
                  <Stack gap={4}>
                    <Group gap={6}>
                      <Text fw={600} size="sm">{e.display_name}</Text>
                      {e.online_workers > 0 ? (
                        <Badge size="xs" color="teal" variant="light">{e.online_workers} online</Badge>
                      ) : (
                        <Badge size="xs" color="gray" variant="outline">no worker</Badge>
                      )}
                    </Group>
                    <Text size="xs" c="dimmed">
                      {e.max_input_images === 1 ? "1 picture" : `1–${e.max_input_images} pictures`}
                      {e.min_vram_gb ? ` · ${e.min_vram_gb} GB GPU` : " · no GPU"}
                    </Text>
                    {e.notes && <Text size="xs">{e.notes}</Text>}
                  </Stack>
                </Group>
              </Radio.Card>
            ))}
          </SimpleGrid>
        </Radio.Group>
        {engine && engine.online_workers === 0 && (
          <Alert color="yellow" variant="light" icon={<IconInfoCircle aria-hidden />}>
            No {engine.display_name} worker is online. You can still queue the job: it waits and starts when one connects.
          </Alert>
        )}
      </Stack>

      <Stack gap="xs">
        <Group justify="space-between" align="baseline">
          <Title order={4}>2. Pictures</Title>
          {engine && (
            <Text size="sm" c={picked.length ? undefined : "red"} aria-live="polite">
              {picked.length} of {engine.max_input_images === 1 ? "1" : `up to ${engine.max_input_images}`} chosen
            </Text>
          )}
        </Group>
        <Text size="sm" c="dimmed">
          Choose a clear photo of the product on its own, ideally from the front. Room scenes (walls, rugs, plants)
          get built into the model.{engine && engine.max_input_images > 1 && " Several views help the engine with the sides it cannot see."}
        </Text>
        {p.images.length === 0 ? (
          <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>This product has no pictures.</Alert>
        ) : (
          <SimpleGrid cols={{ base: 3, sm: 4, lg: 6 }} spacing="sm">
            {p.images.map((img, i) => {
              const order = picked.indexOf(img.id);
              return (
                <Stack key={img.id} gap={4}>
                  <div style={{ position: "relative" }}>
                    <button
                      type="button"
                      className="picture-option"
                      aria-pressed={order >= 0}
                      aria-label={`Picture ${i + 1}${img.is_primary ? ", the store's main picture" : ""}${order >= 0 ? `, chosen as number ${order + 1}` : ""}`}
                      onClick={() => togglePicture(img.id)}
                    >
                      <img src={sizedImage(img.source_url, 360) ?? undefined} alt="" loading="lazy" referrerPolicy="no-referrer" />
                      {order >= 0 && <span className="picture-order" aria-hidden>{order + 1}</span>}
                    </button>
                    <ActionIcon
                      variant="default" size="sm" pos="absolute" top={6} right={6}
                      onClick={() => setZoom(img.source_url)}
                      aria-label={`Enlarge picture ${i + 1}`}
                    >
                      <IconZoomIn size={14} />
                    </ActionIcon>
                  </div>
                  {img.is_primary && <Text size="xs" c="dimmed" ta="center">Store's main picture</Text>}
                </Stack>
              );
            })}
          </SimpleGrid>
        )}
        {limitNote && <Text size="sm" c="orange" aria-live="polite">{limitNote}</Text>}
      </Stack>

      <Accordion variant="contained" radius="md">
        <Accordion.Item value="advanced">
          <Accordion.Control>Advanced settings</Accordion.Control>
          <Accordion.Panel>
            <Stack gap="sm">
              <Textarea
                label="Engine settings (JSON)"
                description="Defaults for this engine are filled in. Change the seed to get a different result."
                autosize
                minRows={3}
                ff="monospace"
                value={paramsText}
                onChange={(e) => setParamsText(e.currentTarget.value)}
                error={params.error}
              />
              <NumberInput
                label="Priority"
                description="Higher runs first. Jobs with the same priority run oldest first."
                min={-100}
                max={100}
                value={priority}
                onChange={setPriority}
                w={220}
              />
            </Stack>
          </Accordion.Panel>
        </Accordion.Item>
      </Accordion>

      <Stack gap={6}>
        <Group>
          <Button
            size="md"
            leftSection={<IconPlayerPlay size={18} aria-hidden />}
            onClick={() => create.mutate()}
            loading={create.isPending}
            disabled={!!blocked}
          >
            Generate 3D model
          </Button>
          {create.isPending && <Text size="sm" c="dimmed">Copying the pictures from the store…</Text>}
          {blocked && !create.isPending && <Text size="sm" c="dimmed">{blocked}</Text>}
        </Group>
        {create.error && (
          <Alert color="red" icon={<IconAlertTriangle aria-hidden />} title="The job was not queued">
            {(create.error as Error).message}
          </Alert>
        )}
      </Stack>

      {(p.jobs.length > 0 || latest) && (
        <Grid gutter="lg">
          <Grid.Col span={{ base: 12, lg: 7 }}>
            <Stack gap="xs">
              <Title order={4}>Latest model</Title>
              {latest ? (
                <>
                  <ModelViewer url={latest.file_url} target={latest.target_dimensions_cm} />
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {latest.engine} · {formatBytes(latest.size_bytes)} · {relativeTime(latest.created_at)} · not checked yet
                    </Text>
                    <Anchor href={latest.file_url} download size="xs">
                      <Group gap={4}><IconDownload size={14} aria-hidden />Download GLB</Group>
                    </Anchor>
                  </Group>
                </>
              ) : (
                <Text size="sm" c="dimmed">The model appears here when a job finishes.</Text>
              )}
            </Stack>
          </Grid.Col>
          <Grid.Col span={{ base: 12, lg: 5 }}>
            <Stack gap="xs">
              <Title order={4}>Jobs for this product</Title>
              {p.jobs.map((job) => <JobCard key={job.id} job={job} />)}
            </Stack>
          </Grid.Col>
        </Grid>
      )}

      <Modal opened={zoom !== null} onClose={() => setZoom(null)} size="xl" title="Picture" centered>
        {zoom && <Image src={sizedImage(zoom, 1400)} alt={p.title} fit="contain" mah="75vh" bg="white" referrerPolicy="no-referrer" />}
      </Modal>
      <ProductDrawer productId={showDetails ? p.id : null} onClose={() => setShowDetails(false)} />
    </Stack>
  );
}
