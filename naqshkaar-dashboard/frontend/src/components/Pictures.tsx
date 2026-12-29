// A product's pictures: bring them by dragging, pasting or choosing; put them in order; say which is the main one, which
// shows another side and which is something else; cut out now, correct the cut-out, delete.
import { ActionIcon, Alert, Badge, Button, FileButton, Group, Menu, Modal, SimpleGrid, Skeleton, Stack, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState, type DragEvent } from "react";

import { api } from "../api";
import { sizedImage, small } from "../format";
import { IconAlertTriangle, IconArrowDown, IconArrowUp, IconCloudUpload, IconDots, IconRefresh, IconUpload } from "../icons";
import type { Picture } from "../types";
import { useAct, useRefresh } from "../work";
import CutoutEditor from "./CutoutEditor";
import ReadSizes from "./ReadSizes";

const MARK: Record<string, { label: string; color: string }> = {
  main: { label: "Main picture", color: "teal" }, side: { label: "Other side", color: "blue" }, not_this: { label: "Not this product", color: "gray" },
};

export default function Pictures({ productId, flat, fromStore }: { productId: number; flat: boolean; fromStore: boolean }) {
  const list = useQuery({ queryKey: ["pictures", productId], queryFn: () => api.pictures(productId) });
  const act = useAct();
  const refresh = useRefresh();
  const [over, setOver] = useState(false);
  const [sending, setSending] = useState<string | null>(null);
  const [editing, setEditing] = useState<Picture | null>(null);
  const [large, setLarge] = useState<Picture | null>(null);
  const [reading, setReading] = useState<Picture | null>(null);
  const busy = useRef(false);

  const send = async (files: File[]) => {
    const pictures = files.filter((f) => f.type.startsWith("image/"));
    if (!pictures.length || busy.current) return;
    busy.current = true;
    for (const [n, file] of pictures.entries()) {
      setSending(`Bringing ${n + 1} of ${pictures.length}…`);
      await api.uploadPicture(productId, file).catch((e: Error) => notifications.show({ color: "red", title: file.name, message: e.message, autoClose: 10000 }));
    }
    busy.current = false;
    setSending(null);
    refresh();
  };
  const latest = useRef(send);
  latest.current = send;
  useEffect(() => {
    const paste = (e: ClipboardEvent) => {
      const files = [...(e.clipboardData?.files ?? [])];
      if (files.length) void latest.current(files);
    };
    window.addEventListener("paste", paste);
    return () => window.removeEventListener("paste", paste);
  }, []);
  const drop = (e: DragEvent) => { e.preventDefault(); setOver(false); void send([...e.dataTransfer.files]); };

  if (list.isPending) return <Skeleton h={240} />;
  if (list.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(list.error as Error).message}</Alert>;
  const pictures = [...list.data].sort((a, b) => Number(b.mark === "main") - Number(a.mark === "main") || a.position - b.position || a.id - b.id);
  const byPlace = [...list.data].sort((a, b) => a.position - b.position || a.id - b.id);
  const move = (p: Picture, step: number) => {
    const ids = byPlace.map((x) => x.id);
    const from = ids.indexOf(p.id), to = from + step;
    if (to < 0 || to >= ids.length) return;
    [ids[from], ids[to]] = [ids[to], ids[from]];
    act.mutate({ run: () => api.orderPictures(productId, ids) });
  };
  return (
    <Stack gap="md">
      <div className="drop" data-over={over} onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={drop}>
        <Group justify="center" gap="sm">
          <IconCloudUpload size={22} aria-hidden />
          <Text size="sm">{sending ?? "Drag pictures here, paste them (Ctrl+V), or"}</Text>
          <FileButton multiple accept="image/jpeg,image/png,image/webp" onChange={(files) => void send(files)}>
            {(props) => <Button {...props} size="xs" variant="light" loading={!!sending} leftSection={<IconUpload size={14} aria-hidden />}>Choose files</Button>}
          </FileButton>
          {fromStore && (
            <Button size="xs" variant="default" leftSection={<IconRefresh size={14} aria-hidden />} loading={act.isPending}
              onClick={() => act.mutate({ run: () => api.fetchPictures(productId), done: "Fetching the store's pictures" })}>Fetch the store's</Button>
          )}
        </Group>
        <Text size="xs" c="dimmed" mt={4}>JPG, PNG or WebP, at most 25 MB. Best: the product alone, whole, in good light. No room, no people.</Text>
      </div>
      {pictures.length === 0 && <Text size="sm" c="dimmed">No pictures yet.</Text>}
      <SimpleGrid cols={{ base: 2, sm: 3, md: 4, lg: 5 }} spacing="sm">
        {pictures.map((p) => {
          const mark = p.mark ? MARK[p.mark] : null;
          const place = byPlace.findIndex((x) => x.id === p.id);
          const src = small(p.cutout_url ?? p.original_url, 480) ?? sizedImage(p.source_url, 400) ?? "";
          return (
            <Stack key={p.id} gap={4}>
              <div className={`picture-tile ${p.cutout_url ? "checker" : ""}`} data-main={p.mark === "main"} data-off={p.mark === "not_this" || !!p.error}>
                <button type="button" onClick={() => setLarge(p)} aria-label={`Picture ${place + 1}, show large`} style={{ all: "unset", cursor: "zoom-in", display: "block", width: "100%", height: "100%" }}>
                  <img src={src} alt="" loading="lazy" referrerPolicy="no-referrer" />
                </button>
                {mark && <Badge size="sm" color={mark.color} pos="absolute" top={6} left={6}>{mark.label}</Badge>}
              </div>
              <Group gap={2} justify="space-between" wrap="nowrap">
                <Group gap={0} wrap="nowrap">
                  <ActionIcon variant="subtle" color="gray" disabled={place === 0 || act.isPending} onClick={() => move(p, -1)} aria-label={`Move picture ${place + 1} forward`}><IconArrowUp size={16} /></ActionIcon>
                  <ActionIcon variant="subtle" color="gray" disabled={place === byPlace.length - 1 || act.isPending} onClick={() => move(p, 1)} aria-label={`Move picture ${place + 1} back`}><IconArrowDown size={16} /></ActionIcon>
                </Group>
                <Text size="xs" c="dimmed" className="numeric">{p.width_px ? `${p.width_px} × ${p.height_px}` : ""}</Text>
                <Menu position="bottom-end" withArrow>
                  <Menu.Target><ActionIcon variant="subtle" aria-label={`Picture ${place + 1}: what to do`}><IconDots size={18} /></ActionIcon></Menu.Target>
                  <Menu.Dropdown>
                    <Menu.Item disabled={p.mark === "main" || !p.original_url} onClick={() => act.mutate({ run: () => api.markPicture(p.id, "main"), done: "It is the main picture" })}>Main picture</Menu.Item>
                    <Menu.Item disabled={p.mark === "side"} onClick={() => act.mutate({ run: () => api.markPicture(p.id, "side") })}>Shows another side</Menu.Item>
                    <Menu.Item disabled={p.mark === "not_this"} onClick={() => act.mutate({ run: () => api.markPicture(p.id, "not_this") })}>Not this product</Menu.Item>
                    {(p.mark === "side" || p.mark === "not_this") && <Menu.Item onClick={() => act.mutate({ run: () => api.markPicture(p.id, null) })}>Take the mark away</Menu.Item>}
                    <Menu.Divider />
                    {!p.cutout_url && <Menu.Item onClick={() => act.mutate({ run: () => api.cutOut(p.id), done: "Removing the background, about 35 seconds" })}>Cut out now</Menu.Item>}
                    {p.original_url && <Menu.Item onClick={() => setEditing(p)}>{p.cutout_url ? "Correct the cut-out" : "Cut out by hand"}</Menu.Item>}
                    {p.original_url && p.piece === null && <Menu.Item onClick={() => setReading(p)}>Read sizes from this picture</Menu.Item>}
                    <Menu.Item color="red" onClick={() => act.mutate({ run: () => api.toBin("picture", p.id), done: "In the bin for 30 days" })}>Delete</Menu.Item>
                  </Menu.Dropdown>
                </Menu>
              </Group>
              {p.piece && <Text size="xs" c="dimmed">Shows only: {p.piece}</Text>}
              {p.ai_mark && <Text size="xs" c="orange">{p.ai_mark === "named" ? "Made by an AI" : "Probably made by an AI"}</Text>}
              {p.origin === "upload" && <Text size="xs" c="dimmed" truncate title={p.file_name ?? ""}>{p.file_name} · {p.added_by}</Text>}
              {p.error && <Text size="xs" c="red">{p.error}</Text>}
            </Stack>
          );
        })}
      </SimpleGrid>
      {editing && <CutoutEditor picture={editing} flat={flat} onClose={() => setEditing(null)}
        onSaved={() => { setEditing(null); notifications.show({ color: "teal", message: "Saved" }); refresh(); }} />}
      {reading && <ReadSizes picture={reading} productId={productId} onClose={() => setReading(null)} />}
      <Modal opened={!!large} onClose={() => setLarge(null)} size="xl" centered title="Picture">
        {large && <img src={small(large.original_url, 1600) ?? sizedImage(large.source_url, 1600) ?? ""} alt="" referrerPolicy="no-referrer" style={{ width: "100%", maxHeight: "75vh", objectFit: "contain", background: "#fff" }} />}
      </Modal>
    </Stack>
  );
}
