// All scraped products. Filters live in the URL, so a refresh, the back button or a shared link
// keeps the view. The summary cards are filters too. Any field can be shown as a column; a row opens
// the full details.
import {
  ActionIcon, Alert, Anchor, Button, Card, Center, Checkbox, Group, Menu, Pagination, Select,
  SimpleGrid, Skeleton, Stack, Switch, Table, Text, TextInput, Title, Tooltip, UnstyledButton,
} from "@mantine/core";
import { useDebouncedValue, useLocalStorage } from "@mantine/hooks";
import {
  IconAlertTriangle, IconChevronDown, IconChevronUp, IconColumns, IconCube, IconExternalLink,
  IconRefresh, IconSearch, IconSelector,
} from "../icons";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  type ColumnDef, flexRender, getCoreRowModel, useReactTable, type VisibilityState,
} from "@tanstack/react-table";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { api } from "../api";
import { CategoryLabel, ConfidenceBadge, ReviewBadge, Status3DBadge } from "../components/Badges";
import ProductDrawer from "../components/ProductDrawer";
import ProductThumb from "../components/ProductThumb";
import {
  absoluteTime, DIMENSION_SOURCE, formatPrice, formatSize, relativeTime, STATUS_3D,
} from "../format";
import type { ProductSummary, Status3D } from "../types";

// table column id -> the API's sort key
const SORTABLE: Record<string, string> = {
  title: "title", category: "category", price: "price", size: "width", status_3d: "status_3d",
  last_scraped: "last_scraped",
};

const DEFAULT_VISIBLE: VisibilityState = {
  brand: false, color: false, material: false, style: false, in_stock: false, placement: false,
  dimension_source: false, source_id: false, images: false, first_seen: false, updated: false,
};

export default function CataloguePage() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const set = (changes: Record<string, string | null>, resetPage = true) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null || v === "") next.delete(k);
      else next.set(k, v);
    }
    if (resetPage) next.delete("page");
    setParams(next, { replace: true });
  };

  const search = params.get("q") ?? "";
  const [searchInput, setSearchInput] = useState(search);
  const [debounced] = useDebouncedValue(searchInput, 300);
  useEffect(() => {
    if (debounced !== search) set({ q: debounced.trim() || null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debounced]);

  const category = params.get("category");
  const status3d = params.get("status") as Status3D | null;
  const review = params.get("review") === "1";
  const inactive = params.get("inactive") === "1";
  const sort = params.get("sort") ?? "title";
  const descending = params.get("desc") === "1";
  const pageSize = Number(params.get("size") ?? 50);
  const page = Math.max(1, Number(params.get("page") ?? 1));
  const openId = params.get("product") ? Number(params.get("product")) : null;

  const products = useQuery({
    queryKey: ["products", { search, category, status3d, review, inactive, sort, descending, page, pageSize }],
    queryFn: () =>
      api.products({
        search, category, status_3d: status3d, needs_review: review || undefined,
        include_inactive: inactive, sort, descending, limit: pageSize, offset: (page - 1) * pageSize,
      }),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.items.some((p) => p.status_3d === "generating") ? 5_000 : false),
  });
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 10_000 });
  const categories = useQuery({ queryKey: ["categories"], queryFn: api.categories, staleTime: 60_000 });

  const [visibility, setVisibility] = useLocalStorage<VisibilityState>({
    key: "catalogue-columns", defaultValue: DEFAULT_VISIBLE,
  });

  const columns = useMemo<ColumnDef<ProductSummary>[]>(() => [
    { id: "picture", header: "Picture", enableHiding: false,
      cell: ({ row }) => <ProductThumb url={row.original.primary_image_url} size={48} alt={row.original.title} /> },
    { id: "title", header: "Product", enableHiding: false,
      cell: ({ row }) => (
        <Stack gap={0} style={{ minWidth: 200, maxWidth: 340 }}>
          <Text size="sm" fw={600} lineClamp={2}>{row.original.title}</Text>
          <Text size="xs" c="dimmed">{row.original.store.name}{!row.original.is_active && " · no longer listed"}</Text>
        </Stack>
      ) },
    { id: "category", header: "Category",
      cell: ({ row }) => <CategoryLabel category={row.original.category} source={row.original.category_source} reasons={row.original.review_reasons} /> },
    { id: "price", header: "Price",
      cell: ({ row }) => <Text size="sm" className="numeric" ta="right" style={{ whiteSpace: "nowrap" }}>{formatPrice(row.original.price, row.original.currency)}</Text> },
    { id: "size", header: "Size W × D × H",
      cell: ({ row }) => (
        <Group gap={6} wrap="nowrap">
          <Text size="sm" className="numeric" style={{ whiteSpace: "nowrap" }}>{formatSize(row.original.dimensions)}</Text>
          <ConfidenceBadge confidence={row.original.dimensions.confidence} source={row.original.dimensions.source} />
        </Group>
      ) },
    { id: "review", header: "Review",
      cell: ({ row }) => <ReviewBadge reasons={row.original.review_reasons} productId={row.original.id} /> },
    { id: "status_3d", header: "3D", enableHiding: false,
      cell: ({ row }) => <Status3DBadge status={row.original.status_3d} /> },
    { id: "last_scraped", header: "Last scraped",
      cell: ({ row }) => (
        <Tooltip label={absoluteTime(row.original.last_scraped_at)}>
          <Text size="sm" c="dimmed">{relativeTime(row.original.last_scraped_at)}</Text>
        </Tooltip>
      ) },
    { id: "brand", header: "Brand", cell: ({ row }) => <Text size="sm">{row.original.brand ?? "—"}</Text> },
    { id: "color", header: "Colour", cell: ({ row }) => <Text size="sm">{row.original.color ?? "—"}</Text> },
    { id: "material", header: "Material", cell: ({ row }) => <Text size="sm">{row.original.material ?? "—"}</Text> },
    { id: "style", header: "Style", cell: ({ row }) => <Text size="sm">{row.original.style ?? "—"}</Text> },
    { id: "in_stock", header: "In stock",
      cell: ({ row }) => <Text size="sm">{row.original.in_stock === null ? "?" : row.original.in_stock ? "Yes" : "No"}</Text> },
    { id: "placement", header: "Placement", cell: ({ row }) => <Text size="sm">{row.original.placement_type ?? "—"}</Text> },
    { id: "dimension_source", header: "Size source",
      cell: ({ row }) => <Text size="sm">{DIMENSION_SOURCE[row.original.dimensions.source ?? ""] ?? "—"}</Text> },
    { id: "source_id", header: "Store id", cell: ({ row }) => <Text size="xs" ff="monospace">{row.original.source_product_id}</Text> },
    { id: "images", header: "Pictures", cell: ({ row }) => <Text size="sm" className="numeric">{row.original.image_count}</Text> },
    { id: "first_seen", header: "First seen", cell: ({ row }) => <Text size="sm">{relativeTime(row.original.first_seen_at)}</Text> },
    { id: "updated", header: "Changed", cell: ({ row }) => <Text size="sm">{relativeTime(row.original.updated_at)}</Text> },
    { id: "actions", header: "", enableHiding: false,
      cell: ({ row }) => (
        <Group gap={4} wrap="nowrap" onClick={(e) => e.stopPropagation()}>
          <Tooltip label="Generate a 3D model">
            <ActionIcon variant="light" onClick={() => navigate(`/generate/${row.original.id}`)} aria-label={`Generate a 3D model of ${row.original.title}`}>
              <IconCube size={16} />
            </ActionIcon>
          </Tooltip>
          <Tooltip label={`Open on ${row.original.store.name}`}>
            <ActionIcon component="a" href={row.original.product_url} target="_blank" rel="noreferrer" variant="subtle" color="gray" aria-label={`Open ${row.original.title} on the store`}>
              <IconExternalLink size={16} />
            </ActionIcon>
          </Tooltip>
        </Group>
      ) },
  ], [navigate]);

  const table = useReactTable({
    data: products.data?.items ?? [],
    columns,
    state: { columnVisibility: visibility },
    onColumnVisibilityChange: (updater) =>
      setVisibility((old) => (typeof updater === "function" ? updater(old) : updater)),
    getCoreRowModel: getCoreRowModel(),
    manualPagination: true,
    manualSorting: true,
  });

  const toggleSort = (columnId: string) => {
    const key = SORTABLE[columnId];
    if (sort === key) set({ desc: descending ? null : "1" });
    else set({ sort: key, desc: null });
  };

  const total = products.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const filtered = !!(search || category || status3d || review || inactive);
  const c = stats.data?.catalogue;

  const statCards: { label: string; value?: number; active: boolean; onClick: () => void; color?: string }[] = [
    { label: "Products", value: c?.products, active: !status3d && !review, onClick: () => set({ status: null, review: null }) },
    { label: STATUS_3D.none.label, value: c?.no_model, active: status3d === "none", onClick: () => set({ status: "none", review: null }) },
    { label: STATUS_3D.generating.label, value: c?.generating, active: status3d === "generating", onClick: () => set({ status: "generating", review: null }), color: "blue" },
    { label: STATUS_3D.model_ready.label, value: c?.model_ready, active: status3d === "model_ready", onClick: () => set({ status: "model_ready", review: null }), color: "teal" },
    { label: "Needs review", value: c?.needs_review, active: review, onClick: () => set({ review: review ? null : "1", status: null }), color: "orange" },
  ];

  return (
    <Stack gap="md">
      <Group justify="space-between">
        <Title order={2}>Catalogue</Title>
        <Tooltip label="Refresh">
          <ActionIcon variant="subtle" color="gray" size="lg" onClick={() => { products.refetch(); stats.refetch(); }} loading={products.isFetching} aria-label="Refresh">
            <IconRefresh size={18} />
          </ActionIcon>
        </Tooltip>
      </Group>

      <SimpleGrid cols={{ base: 2, sm: 3, md: 5 }} spacing="sm">
        {statCards.map((s) => (
          <UnstyledButton key={s.label} onClick={s.onClick} aria-pressed={s.active}>
            <Card withBorder padding="sm" style={s.active ? { borderColor: "var(--mantine-primary-color-filled)", boxShadow: "0 0 0 1px var(--mantine-primary-color-filled)" } : undefined}>
              <Text size="xs" c="dimmed" tt="uppercase" fw={600}>{s.label}</Text>
              {s.value === undefined ? <Skeleton h={30} w={50} mt={4} /> : <Text fz={28} fw={700} c={s.color} className="numeric">{s.value}</Text>}
            </Card>
          </UnstyledButton>
        ))}
      </SimpleGrid>

      <Group gap="sm" align="flex-end" wrap="wrap">
        <TextInput
          label="Search"
          placeholder="Product name"
          leftSection={<IconSearch size={16} aria-hidden />}
          value={searchInput}
          onChange={(e) => setSearchInput(e.currentTarget.value)}
          w={240}
        />
        <Select
          label="Category"
          placeholder="All categories"
          clearable
          searchable
          value={category}
          onChange={(v) => set({ category: v })}
          data={[
            ...(categories.data ?? []).map((cat) => ({ value: cat.slug, label: `${cat.name} (${cat.products})` })),
            { value: "unmapped", label: "No category" },
          ]}
          w={220}
        />
        <Select
          label="3D model"
          placeholder="Any"
          clearable
          value={status3d}
          onChange={(v) => set({ status: v })}
          data={(Object.keys(STATUS_3D) as Status3D[]).map((s) => ({ value: s, label: STATUS_3D[s].label }))}
          w={170}
        />
        <Stack gap={6} pb={4}>
          <Switch label="Needs review only" checked={review} onChange={(e) => set({ review: e.currentTarget.checked ? "1" : null })} />
          <Switch label="Include products no longer listed" checked={inactive} onChange={(e) => set({ inactive: e.currentTarget.checked ? "1" : null })} />
        </Stack>
        <Menu closeOnItemClick={false} position="bottom-end" withArrow>
          <Menu.Target>
            <Button variant="default" leftSection={<IconColumns size={16} aria-hidden />} ml="auto">Columns</Button>
          </Menu.Target>
          <Menu.Dropdown>
            <Menu.Label>Show columns</Menu.Label>
            {table.getAllLeafColumns().filter((col) => col.getCanHide()).map((col) => (
              <Menu.Item key={col.id} onClick={() => col.toggleVisibility()}>
                <Checkbox size="xs" label={String(col.columnDef.header)} checked={col.getIsVisible()} readOnly tabIndex={-1} />
              </Menu.Item>
            ))}
            <Menu.Divider />
            <Menu.Item onClick={() => setVisibility(DEFAULT_VISIBLE)}>Reset to default</Menu.Item>
          </Menu.Dropdown>
        </Menu>
      </Group>

      {products.error && (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />} title="Could not load products">
          {(products.error as Error).message}{" "}
          <Anchor component="button" onClick={() => products.refetch()}>Try again</Anchor>
        </Alert>
      )}

      <Table.ScrollContainer minWidth={900}>
        <Table highlightOnHover verticalSpacing="xs" stickyHeader aria-label="Products" aria-busy={products.isFetching}>
          <Table.Thead>
            {table.getHeaderGroups().map((group) => (
              <Table.Tr key={group.id}>
                {group.headers.map((header) => {
                  const key = SORTABLE[header.column.id];
                  const sorted = key && sort === key ? (descending ? "descending" : "ascending") : undefined;
                  return (
                    <Table.Th key={header.id} aria-sort={sorted ?? (key ? "none" : undefined)} style={{ whiteSpace: "nowrap" }}>
                      {key ? (
                        <UnstyledButton onClick={() => toggleSort(header.column.id)} aria-label={`Sort by ${String(header.column.columnDef.header)}`}>
                          <Group gap={4} wrap="nowrap">
                            <Text size="sm" fw={600}>{flexRender(header.column.columnDef.header, header.getContext())}</Text>
                            {sorted === "ascending" ? <IconChevronUp size={14} aria-hidden /> : sorted === "descending" ? <IconChevronDown size={14} aria-hidden /> : <IconSelector size={14} aria-hidden opacity={0.5} />}
                          </Group>
                        </UnstyledButton>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </Table.Th>
                  );
                })}
              </Table.Tr>
            ))}
          </Table.Thead>
          <Table.Tbody>
            {products.isPending &&
              Array.from({ length: 6 }).map((_, i) => (
                <Table.Tr key={i}><Table.Td colSpan={table.getVisibleLeafColumns().length}><Skeleton h={40} /></Table.Td></Table.Tr>
              ))}
            {table.getRowModel().rows.map((row) => (
              <Table.Tr
                key={row.id}
                className="clickable-row"
                tabIndex={0}
                onClick={() => set({ product: String(row.original.id) }, false)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    set({ product: String(row.original.id) }, false);
                  }
                }}
                aria-label={`${row.original.title}: open details`}
              >
                {row.getVisibleCells().map((cell) => (
                  <Table.Td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>

      {products.data && total === 0 && (
        <Center py="xl">
          <Stack align="center" gap="xs">
            <Text fw={600}>{filtered ? "No products match these filters" : "No products yet"}</Text>
            {filtered ? (
              <Button variant="light" onClick={() => { setSearchInput(""); setParams(new URLSearchParams(), { replace: true }); }}>Clear filters</Button>
            ) : (
              <Text size="sm" c="dimmed">Run the scraper: python -m catalogue.cli scrape habitt --limit 20</Text>
            )}
          </Stack>
        </Center>
      )}

      {total > 0 && (
        <Group justify="space-between">
          <Text size="sm" c="dimmed" className="numeric">
            {(page - 1) * pageSize + 1}–{Math.min(page * pageSize, total)} of {total}
          </Text>
          <Group gap="sm">
            <Select
              aria-label="Rows per page"
              value={String(pageSize)}
              onChange={(v) => set({ size: v })}
              data={["25", "50", "100", "200"]}
              w={90}
              size="xs"
            />
            <Pagination value={page} onChange={(p) => set({ page: String(p) }, false)} total={pages} size="sm" />
          </Group>
        </Group>
      )}

      <ProductDrawer productId={openId} onClose={() => set({ product: null }, false)} />
    </Stack>
  );
}
