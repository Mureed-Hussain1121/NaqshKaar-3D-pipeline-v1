// All products: the stores' and those added by hand. Filters live in the address, so a refresh, the back button or a
// shared link keeps the view. Choose some, and do one thing to all of them. A row opens the product's page.
import {
  ActionIcon, Alert, Anchor, Badge, Button, Card, Center, Checkbox, Group, Menu, Pagination, Select,
  Skeleton, Stack, Switch, Table, Text, TextInput, Title, Tooltip, UnstyledButton,
} from "@mantine/core";
import { useDebouncedValue, useLocalStorage, useMediaQuery } from "@mantine/hooks";
import {
  IconAlertTriangle, IconChevronDown, IconChevronUp, IconColumns, IconExternalLink, IconPlus,
  IconRefresh, IconSearch, IconSelector, IconStarFilled,
} from "../icons";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  type ColumnDef, flexRender, getCoreRowModel, useReactTable, type VisibilityState,
} from "@tanstack/react-table";
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { api } from "../api";
import { CategoryLabel, ConfidenceBadge, ReviewBadge, Status3DBadge } from "../components/Badges";
import BulkBar from "../components/BulkBar";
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
  dimension_source: false, source_id: false, images: false, first_seen: false, updated: false, last_scraped: false,
};

const LIVE: Record<ProductSummary["live"], { label: string; color: string } | null> = {
  live: { label: "Live", color: "grape" }, hidden: { label: "Hidden", color: "gray" }, none: null,
};

function LiveBadge({ live }: { live: ProductSummary["live"] }) {
  const l = LIVE[live];
  return l && <Badge size="sm" variant="light" color={l.color}>{l.label}</Badge>;
}

export default function ProductsPage() {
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
  const store = params.get("store");
  const live = params.get("live");
  const held = params.get("held");
  const own = params.get("own") === "1";
  const selected = params.get("list") === "1";
  const small = useMediaQuery("(max-width: 48em)") ?? false;
  const [chosen, setChosen] = useState<Map<number, ProductSummary>>(new Map());
  const choose = (p: ProductSummary, on: boolean) =>
    setChosen((old) => {
      const next = new Map(old);
      if (on) next.set(p.id, p);
      else next.delete(p.id);
      return next;
    });

  const products = useQuery({
    queryKey: ["products", { search, category, status3d, review, inactive, sort, descending, page, pageSize, store, live, held, own, selected }],
    queryFn: () =>
      api.products({
        search, category, status_3d: status3d, needs_review: review || undefined, store, live, held, own, selected,
        include_inactive: inactive, sort, descending, limit: pageSize, offset: (page - 1) * pageSize,
      }),
    placeholderData: keepPreviousData,
    refetchInterval: (q) => (q.state.data?.items.some((p) => p.status_3d === "generating") ? 5_000 : false),
  });
  const filters = useQuery({ queryKey: ["filters"], queryFn: api.filters, staleTime: 30_000 });
  const categories = useQuery({ queryKey: ["categories"], queryFn: api.categories, staleTime: 60_000 });

  const [visibility, setVisibility] = useLocalStorage<VisibilityState>({
    key: "catalogue-columns", defaultValue: DEFAULT_VISIBLE,
  });

  const columns = useMemo<ColumnDef<ProductSummary>[]>(() => [
    { id: "choose", header: "", enableHiding: false,
      cell: ({ row }) => (
        <div onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()}>
          <Checkbox size="sm" checked={chosen.has(row.original.id)} aria-label={`Choose ${row.original.title}`}
            onChange={(e) => choose(row.original, e.currentTarget.checked)} />
        </div>
      ) },
    { id: "picture", header: "Picture", enableHiding: false,
      cell: ({ row }) => <ProductThumb url={row.original.primary_image_url} size={48} alt={row.original.title} /> },
    { id: "title", header: "Product", enableHiding: false,
      cell: ({ row }) => (
        <Stack gap={0} style={{ minWidth: 200, maxWidth: 340 }}>
          <Text size="sm" fw={600} lineClamp={2}>
            {row.original.selected && <IconStarFilled size={12} color="var(--mantine-color-yellow-5)" role="img" aria-label="On the working list" />}{" "}
            {row.original.title}
          </Text>
          <Text size="xs" c="dimmed">
            {row.original.retailer}{row.original.variant_label && ` · ${row.original.variant_label}`}{row.original.own && " · added by us"}{row.original.pieces > 1 && ` · set, ${row.original.pieces} pieces`}
            {row.original.edited && " · changed"}{!row.original.is_active && " · no longer listed"}
          </Text>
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
      cell: ({ row }) => <Group gap={4}><Status3DBadge status={row.original.status_3d} /><LiveBadge live={row.original.live} /></Group> },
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
          {row.original.product_url && (
            <Tooltip label={`Open on ${row.original.retailer}`}>
              <ActionIcon component="a" href={row.original.product_url} target="_blank" rel="noreferrer" variant="subtle" color="gray" aria-label={`Open ${row.original.title} on the store`}>
                <IconExternalLink size={16} />
              </ActionIcon>
            </Tooltip>
          )}
        </Group>
      ) },
  ], [chosen]);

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
  const filtered = [...params.keys()].some((k) => !["page", "size", "sort", "desc"].includes(k));
  const items = products.data?.items ?? [];
  const allHere = items.length > 0 && items.every((p) => chosen.has(p.id));
  const open = (id: number) => navigate(`/products/${id}`);

  return (
    <Stack gap="md">
      <Group justify="space-between">
        <Title order={2}>Products</Title>
        <Group gap="xs">
          <Tooltip label="Refresh">
            <ActionIcon variant="subtle" color="gray" size="lg" onClick={() => products.refetch()} loading={products.isFetching} aria-label="Refresh">
              <IconRefresh size={18} />
            </ActionIcon>
          </Tooltip>
          <Button component={Link} to="/products/new" leftSection={<IconPlus size={16} aria-hidden />}>Add a product</Button>
        </Group>
      </Group>

      <Group gap="sm" align="flex-end" wrap="wrap">
        <TextInput
          label="Search"
          placeholder="Name or number"
          leftSection={<IconSearch size={16} aria-hidden />}
          value={searchInput}
          onChange={(e) => setSearchInput(e.currentTarget.value)}
          w={{ base: "100%", sm: 220 }}
        />
        <Select label="Store" placeholder="All stores" clearable value={store} onChange={(v) => set({ store: v })} w={{ base: "calc(50% - 6px)", sm: 160 }}
          data={(filters.data?.stores ?? []).map((x) => ({ value: x.slug, label: `${x.name} (${x.products})` }))} />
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
          w={{ base: "calc(50% - 6px)", sm: 200 }}
        />
        <Select
          label="3D model"
          placeholder="Any"
          clearable
          value={status3d}
          onChange={(v) => set({ status: v })}
          data={(Object.keys(STATUS_3D) as Status3D[]).map((s) => ({ value: s, label: STATUS_3D[s].label }))}
          w={{ base: "calc(50% - 6px)", sm: 150 }}
        />
        <Select label="In the app" placeholder="Any" clearable value={live} onChange={(v) => set({ live: v })} w={{ base: "calc(50% - 6px)", sm: 130 }}
          data={[{ value: "live", label: "Live" }, { value: "hidden", label: "Hidden" }, { value: "none", label: "Not in the app" }]} />
        <Select label="Held back for" placeholder="Any or none" clearable value={held} onChange={(v) => set({ held: v })} w={{ base: "100%", sm: 230 }}
          data={(filters.data?.held ?? []).map((h) => ({ value: h.code, label: `${h.label} (${h.products})` }))} />
        <Group gap="md" pb={6}>
          <Switch size="sm" label="Working list" checked={selected} onChange={(e) => set({ list: e.currentTarget.checked ? "1" : null })} />
          <Switch size="sm" label="Added by us" checked={own} onChange={(e) => set({ own: e.currentTarget.checked ? "1" : null })} />
          <Switch size="sm" label="No longer listed too" checked={inactive} onChange={(e) => set({ inactive: e.currentTarget.checked ? "1" : null })} />
        </Group>
        <Menu closeOnItemClick={false} position="bottom-end" withArrow>
          <Menu.Target>
            <Button variant="default" leftSection={<IconColumns size={16} aria-hidden />} ml="auto" visibleFrom="sm">Columns</Button>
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

      {small && (
        <Stack gap="xs">
          {products.isPending && Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} h={84} />)}
          {items.map((p) => (
            <Card key={p.id} withBorder padding="xs" className="product-card" onClick={() => open(p.id)}>
              <Group gap="sm" wrap="nowrap" align="flex-start">
                <div onClick={(e) => e.stopPropagation()}>
                  <Checkbox mt={4} size="md" checked={chosen.has(p.id)} aria-label={`Choose ${p.title}`} onChange={(e) => choose(p, e.currentTarget.checked)} />
                </div>
                <ProductThumb url={p.primary_image_url} size={64} alt={p.title} />
                <Stack gap={2} style={{ minWidth: 0, flex: 1 }}>
                  <Anchor component={Link} to={`/products/${p.id}`} size="sm" fw={600} lineClamp={2} onClick={(e) => e.stopPropagation()}>{p.title}</Anchor>
                  <Text size="xs" c="dimmed">{p.retailer} · {formatPrice(p.price, p.currency)} · {formatSize(p.dimensions)}{p.pieces > 1 && ` · set, ${p.pieces} pieces`}</Text>
                  <Group gap={4}><Status3DBadge status={p.status_3d} /><LiveBadge live={p.live} />{p.review_reasons.length > 0 && <ReviewBadge reasons={p.review_reasons} productId={p.id} />}</Group>
                </Stack>
              </Group>
            </Card>
          ))}
        </Stack>
      )}

      {!small && <Table.ScrollContainer minWidth={900}>
        <Table highlightOnHover verticalSpacing="xs" stickyHeader aria-label="Products" aria-busy={products.isFetching}>
          <Table.Thead>
            {table.getHeaderGroups().map((group) => (
              <Table.Tr key={group.id}>
                {group.headers.map((header) => {
                  const key = SORTABLE[header.column.id];
                  const sorted = key && sort === key ? (descending ? "descending" : "ascending") : undefined;
                  return (
                    <Table.Th key={header.id} aria-sort={sorted ?? (key ? "none" : undefined)} style={{ whiteSpace: "nowrap" }}>
                      {header.column.id === "choose" ? (
                        <Checkbox size="sm" checked={allHere} indeterminate={!allHere && items.some((p) => chosen.has(p.id))} aria-label="Choose everything on this page"
                          onChange={(e) => { const on = e.currentTarget.checked; items.forEach((p) => choose(p, on)); }} />
                      ) : key ? (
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
                onClick={() => open(row.original.id)}
                onKeyDown={(e) => {
                  if (e.target === e.currentTarget && (e.key === "Enter" || e.key === " ")) {
                    e.preventDefault();
                    open(row.original.id);
                  }
                }}
                aria-label={`${row.original.title}: open`}
              >
                {row.getVisibleCells().map((cell) => (
                  <Table.Td key={cell.id}>{flexRender(cell.column.columnDef.cell, cell.getContext())}</Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>}

      {products.data && total === 0 && (
        <Center py="xl">
          <Stack align="center" gap="xs">
            <Text fw={600}>{filtered ? "No products match these filters" : "No products yet"}</Text>
            {filtered ? (
              <Button variant="light" onClick={() => { setSearchInput(""); setParams(new URLSearchParams(), { replace: true }); }}>Clear filters</Button>
            ) : (
              <Text size="sm" c="dimmed">Read a store on the <Anchor component={Link} to="/stores" size="sm">Stores</Anchor> page, or add a product.</Text>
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

      {chosen.size > 0 && <BulkBar chosen={[...chosen.values()]} categories={categories.data ?? []} onClear={() => setChosen(new Map())} />}
    </Stack>
  );
}
