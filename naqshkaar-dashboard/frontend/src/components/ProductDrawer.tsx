// Everything known about one product, opened from a table row. Decision-relevant facts first:
// pictures, key facts, what needs review (with the command that fixes it), the 3D state; then the
// full description, specification and identifiers.
import {
  ActionIcon, Alert, Anchor, Badge, Button, Code, CopyButton, Divider, Drawer, Group,
  ScrollArea, SimpleGrid, Skeleton, Stack, Table, Text, Title, Tooltip, UnstyledButton,
} from "@mantine/core";
import {
  IconAlertTriangle, IconCheck, IconCopy, IconCube, IconDownload, IconExternalLink,
} from "../icons";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import { api } from "../api";
import {
  absoluteTime, DIMENSION_SOURCE, explainReason, formatBytes, formatPrice, formatSize, relativeTime,
  sizedImage,
} from "../format";
import type { ProductDetail } from "../types";
import { CategoryLabel, ConfidenceBadge, Status3DBadge } from "./Badges";
import JobCard from "./JobCard";
import ModelViewer from "./LazyModelViewer";

export default function ProductDrawer({ productId, onClose }: { productId: number | null; onClose: () => void }) {
  const product = useQuery({
    queryKey: ["product", productId],
    queryFn: () => api.product(productId!),
    enabled: productId !== null,
    refetchInterval: (q) => (q.state.data?.status_3d === "generating" ? 3_000 : false),
  });
  return (
    <Drawer
      opened={productId !== null}
      onClose={onClose}
      position="right"
      size="min(860px, 100%)"
      title={<Text fw={700} size="lg" lineClamp={1}>{product.data?.title ?? "Product"}</Text>}
      scrollAreaComponent={ScrollArea.Autosize}
    >
      {product.isPending && <Skeleton h={400} />}
      {product.error && (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(product.error as Error).message}</Alert>
      )}
      {product.data && <Details p={product.data} />}
    </Drawer>
  );
}

function Section({ title, children, action }: { title: string; children: ReactNode; action?: ReactNode }) {
  return (
    <Stack gap="xs">
      <Group justify="space-between">
        <Title order={4}>{title}</Title>
        {action}
      </Group>
      {children}
    </Stack>
  );
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <Stack gap={0}>
      <Text size="xs" c="dimmed" tt="uppercase" fw={600}>{label}</Text>
      <div>{children}</div>
    </Stack>
  );
}

function Details({ p }: { p: ProductDetail }) {
  const navigate = useNavigate();
  const [picture, setPicture] = useState(0);
  useEffect(() => setPicture(0), [p.id]);
  const shown = p.images[picture] ?? p.images[0];
  const latest = p.assets[0];
  const spec = (p.attributes?.spec ?? {}) as Record<string, string>;

  return (
    <Stack gap="lg">
      <Group gap="xs">
        <Status3DBadge status={p.status_3d} />
        {!p.is_active && <Badge color="gray">No longer listed by the store</Badge>}
        <Anchor href={p.product_url} target="_blank" rel="noreferrer" size="sm">
          <Group gap={4}>Open on {p.store.name} <IconExternalLink size={14} aria-hidden /></Group>
        </Anchor>
      </Group>

      {p.images.length > 0 && (
        <Stack gap="xs">
          <div className="picture-frame">
            <img
              key={shown.id}
              src={sizedImage(shown.source_url, 900) ?? undefined}
              alt={`${p.title}, picture ${picture + 1} of ${p.images.length}`}
              referrerPolicy="no-referrer"
            />
          </div>
          <Group gap={6}>
            {p.images.map((img, i) => (
              <UnstyledButton
                key={img.id}
                onClick={() => setPicture(i)}
                aria-label={`Show picture ${i + 1}`}
                aria-pressed={i === picture}
                style={{ outline: i === picture ? "2px solid var(--mantine-primary-color-filled)" : undefined, borderRadius: 6 }}
              >
                <img src={sizedImage(img.source_url, 120) ?? undefined} alt="" width={56} height={56} className="thumb" referrerPolicy="no-referrer" />
              </UnstyledButton>
            ))}
          </Group>
        </Stack>
      )}

      <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="md">
        <Fact label="Price"><Text fw={600} className="numeric">{formatPrice(p.price, p.currency)}</Text></Fact>
        <Fact label="Category"><CategoryLabel category={p.category} source={p.category_source} reasons={p.review_reasons} /></Fact>
        <Fact label="In stock"><Text>{p.in_stock === null ? "Unknown" : p.in_stock ? "Yes" : "No"}</Text></Fact>
        <Fact label="Size (W × D × H)">
          <Group gap={6}>
            <Text className="numeric">{formatSize(p.dimensions)}</Text>
            <ConfidenceBadge confidence={p.dimensions.confidence} source={p.dimensions.source} />
          </Group>
          {p.dimensions.source && <Text size="xs" c="dimmed">{DIMENSION_SOURCE[p.dimensions.source] ?? p.dimensions.source}</Text>}
        </Fact>
        <Fact label="Placement"><Text>{p.placement_type ?? "—"}</Text></Fact>
        <Fact label="Brand"><Text>{p.brand ?? "—"}</Text></Fact>
        <Fact label="Colour"><Text>{p.color ?? "—"}</Text></Fact>
        <Fact label="Material"><Text>{p.material ?? "—"}</Text></Fact>
        <Fact label="Style"><Text>{p.style ?? "—"}</Text></Fact>
      </SimpleGrid>

      <Section title="Review">
        {p.review_reasons.length === 0 ? (
          <Group gap={6}><IconCheck size={16} color="var(--mantine-color-teal-6)" aria-hidden /><Text size="sm">Nothing to review.</Text></Group>
        ) : (
          <Stack gap="xs">
            {p.review_reasons.map((raw) => {
              const r = explainReason(raw, p.id);
              return (
                <Alert key={raw} color="orange" variant="light" title={r.label} icon={<IconAlertTriangle aria-hidden />}>
                  <Stack gap={6}>
                    <Text size="sm">{r.help}</Text>
                    {r.fix && (
                      <Group gap={6} wrap="nowrap">
                        <Text size="xs" c="dimmed">Fix on the scraper machine:</Text>
                        <Code style={{ overflowX: "auto" }}>{r.fix}</Code>
                        <CopyButton value={r.fix}>
                          {({ copied, copy }) => (
                            <Tooltip label={copied ? "Copied" : "Copy command"}>
                              <ActionIcon variant="subtle" size="sm" onClick={copy} aria-label="Copy command">
                                {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
                              </ActionIcon>
                            </Tooltip>
                          )}
                        </CopyButton>
                      </Group>
                    )}
                  </Stack>
                </Alert>
              );
            })}
          </Stack>
        )}
      </Section>

      <Section
        title="3D model"
        action={
          <Button size="xs" leftSection={<IconCube size={14} aria-hidden />} onClick={() => navigate(`/generate/${p.id}`)}>
            {p.assets.length ? "Generate again" : "Generate 3D model"}
          </Button>
        }
      >
        {latest ? (
          <Stack gap="xs">
            <ModelViewer url={latest.file_url} target={latest.target_dimensions_cm} />
            <Group justify="space-between">
              <Text size="xs" c="dimmed">
                {latest.engine} · {formatBytes(latest.size_bytes)} · {relativeTime(latest.created_at)} · not checked yet
              </Text>
              <Anchor href={latest.file_url} download size="xs">
                <Group gap={4}><IconDownload size={14} aria-hidden />Download GLB</Group>
              </Anchor>
            </Group>
          </Stack>
        ) : (
          <Text size="sm" c="dimmed">No model yet.</Text>
        )}
        {p.jobs.slice(0, 3).map((job) => <JobCard key={job.id} job={job} />)}
      </Section>

      {p.description && (
        <Section title="Description">
          <Text size="sm" style={{ whiteSpace: "pre-line" }}>{p.description.replace(/\n{2,}/g, "\n")}</Text>
        </Section>
      )}

      {Object.keys(spec).length > 0 && (
        <Section title="Specification from the store">
          <Table striped withTableBorder fz="sm">
            <Table.Tbody>
              {Object.entries(spec).map(([k, v]) => (
                <Table.Tr key={k}><Table.Th w="35%">{k}</Table.Th><Table.Td>{v}</Table.Td></Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Section>
      )}

      <Divider />
      <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="md">
        <Fact label="Product id"><Text size="sm" className="numeric">{p.id}</Text></Fact>
        <Fact label="Store id"><Text size="sm">{p.source_product_id}</Text></Fact>
        <Fact label="Store"><Text size="sm">{p.store.name}</Text></Fact>
        <Fact label="First seen"><Text size="sm">{absoluteTime(p.first_seen_at)}</Text></Fact>
        <Fact label="Last scraped"><Text size="sm">{absoluteTime(p.last_scraped_at)}</Text></Fact>
        <Fact label="Changed"><Text size="sm">{absoluteTime(p.updated_at)}</Text></Fact>
      </SimpleGrid>
    </Stack>
  );
}
