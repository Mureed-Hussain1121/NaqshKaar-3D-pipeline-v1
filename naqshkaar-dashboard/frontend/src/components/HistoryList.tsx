// Who did what, when, before and after.
import { Anchor, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";

import { absoluteTime, relativeTime } from "../format";
import type { HistoryItem } from "../types";

function said(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.length > 6 ? `${value.length} things` : value.map(said).join(" × ");
  if (typeof value === "object") return Object.entries(value).map(([k, v]) => `${k.replace(/_/g, " ")}: ${said(v) || "nothing"}`).join(", ");
  return String(value);
}

export default function HistoryList({ items, withProduct = false }: { items: HistoryItem[]; withProduct?: boolean }) {
  if (!items.length) return <Text size="sm" c="dimmed">Nothing yet.</Text>;
  return (
    <Stack gap="xs">
      {items.map((h) => (
        <div key={h.id}>
          <Text size="sm">
            <b>{h.who}</b> {h.words}
            {withProduct && h.product_id !== null && <> · <Anchor component={Link} to={`/products/${h.product_id}`} size="sm">{h.title ?? `Product ${h.product_id}`}</Anchor></>}
            {(!withProduct || h.product_id === null) && h.title && h.product_id === null && ` · ${h.title}`}
            <Text span size="xs" c="dimmed" title={absoluteTime(h.at)}> · {relativeTime(h.at)}</Text>
          </Text>
          {(h.before !== null || h.after !== null) && (
            <Text size="xs" c="dimmed" lineClamp={3}>{h.before !== null && `Before: ${said(h.before)}. `}{h.after !== null && `After: ${said(h.after)}`}</Text>
          )}
        </div>
      ))}
    </Stack>
  );
}
