// The pieces of a set: how the app will place them, and for each piece its model and the ways to get one.
import { Alert, Anchor, Badge, Button, Center, FileButton, Group, Menu, Modal, Paper, SimpleGrid, Skeleton, Stack, Text, Title } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";

import { api } from "../api";
import { feet, sizedImage, small } from "../format";
import { IconAlertTriangle, IconCheck, IconCube, IconScissors, IconUpload } from "../icons";
import type { Asset, Picture, SetPiece } from "../types";
import { useAct, useRefresh } from "../work";
import CutoutEditor from "./CutoutEditor";
import { LazySetStage } from "./LazyModelViewer";
import SplitModel from "./SplitModel";

const STATE: Record<SetPiece["state"], { label: string; color: string }> = {
  no_size: { label: "No size yet", color: "red" }, approved: { label: "Approved", color: "teal" }, making: { label: "Being made", color: "blue" },
  to_review: { label: "To review", color: "yellow" }, failed: { label: "Job failed", color: "red" }, none: { label: "Labelled box", color: "gray" },
};

const sizeOf = (s: number[]) => `${s.join(" × ")} cm (${s.map(feet).join(" × ")})`;

export default function SetPieces({ productId }: { productId: number }) {
  const set = useQuery({
    queryKey: ["set", productId], queryFn: () => api.set(productId),
    refetchInterval: (q) => (q.state.data?.pieces.some((p) => p.state === "making") ? 4_000 : false),
  });
  const pictures = useQuery({ queryKey: ["pictures", productId], queryFn: () => api.pictures(productId) });
  const act = useAct();
  const refresh = useRefresh();
  const [choosing, setChoosing] = useState<{ piece: SetPiece; cutOut: boolean } | null>(null);
  const [editing, setEditing] = useState<{ picture: Picture; make: boolean } | null>(null);
  const [splitting, setSplitting] = useState<Asset | null>(null);
  if (set.isPending) return <Skeleton h={420} />;
  if (set.error) return <Alert color="red" icon={<IconAlertTriangle aria-hidden />}>{(set.error as Error).message}</Alert>;
  const { pieces, placed, count } = set.data;
  if (!pieces.length) return <Text size="sm" c="dimmed">This product is one piece. Write down its pieces under Details when it is sold as a set.</Text>;
  const main = pieces.find((p) => p.main);
  const splittable = main?.models.filter((m) => m.fitted && !["received", "checking"].includes(m.status)) ?? [];
  const all = pictures.data ?? [];
  const make = (picture: Picture, params?: Record<string, unknown>) =>
    act.mutate({ run: () => api.regenerate(productId, { picture_id: picture.id, ...params }), done: picture.cutout_url ? "In the queue for the GPU" : "Removing the background, about 35 seconds" });
  return (
    <Stack gap="md">
      {placed ? (
        <div>
          <LazySetStage placed={placed} height={380} />
          <Text size="xs" c="dimmed" mt={4}>Set, {count} pieces, as the app places them. Pink boxes are the listed sizes. A piece without a model is a labelled box in the app: the set can be published like this.</Text>
        </div>
      ) : <Alert color="orange" icon={<IconAlertTriangle aria-hidden />}>A piece has no size yet. Give every piece its size under Details.</Alert>}
      {splittable.length > 0 && (
        <Paper withBorder p="sm">
          <Group justify="space-between" gap="xs">
            <Text size="sm" style={{ flex: "1 1 260px" }}>Does a model show the whole set? Cut it into its pieces.</Text>
            <Menu position="bottom-end" withArrow>
              <Menu.Target><Button size="xs" variant="default" leftSection={<IconScissors size={14} aria-hidden />}>Split a model</Button></Menu.Target>
              <Menu.Dropdown>{splittable.map((m) => <Menu.Item key={m.id} onClick={() => setSplitting(m)}>{m.uploaded_by ? "Uploaded" : `Try ${m.candidate + 1}`} · {m.id.slice(0, 8)}</Menu.Item>)}</Menu.Dropdown>
            </Menu>
          </Group>
        </Paper>
      )}
      <SimpleGrid cols={{ base: 1, md: 2 }} spacing="sm">
        {pieces.map((p) => {
          const photos = all.filter((x) => p.picture_ids.includes(x.id) && x.mark !== "not_this");
          const chosen = photos.find((x) => x.chosen) ?? photos[0];
          const best = p.models.find((m) => m.status === "approved") ?? p.models.find((m) => m.status === "in_review");
          const lent = p.sold_alone.filter((o) => o.asset_id);
          return (
            <Paper key={p.key} withBorder p="sm">
              <Stack gap="xs">
                <Group justify="space-between" wrap="nowrap" align="flex-start">
                  <div style={{ minWidth: 0 }}>
                    <Title order={4} style={{ overflowWrap: "anywhere" }}>{p.quantity > 1 && `${p.quantity} × `}{p.name}</Title>
                    <Text size="xs" c={p.size_cm ? "dimmed" : "red"}>{p.size_cm ? sizeOf(p.size_cm) : "No size"}{p.size_cm && (p.size_source === "store" ? " · from the store" : " · typed by a person")}</Text>
                  </div>
                  <Badge variant="light" color={STATE[p.state].color} style={{ flexShrink: 0 }}>{p.main && p.state === "none" ? "No model yet" : STATE[p.state].label}</Badge>
                </Group>
                {p.main ? (
                  <>
                    <Text size="sm">The main piece: its model is the product's own.</Text>
                    <Group gap="xs">
                      <Button size="xs" component={Link} to={`/generate/${productId}`} leftSection={<IconCube size={14} aria-hidden />}>Make a model</Button>
                      {best?.status === "in_review" && <Button size="xs" color="teal" component={Link} to={`/review/${productId}`} leftSection={<IconCheck size={14} aria-hidden />}>Review it</Button>}
                    </Group>
                  </>
                ) : (
                  <>
                    {photos.length > 0 && (
                      <Group gap={6}>
                        {photos.map((x) => (
                          <button key={x.id} type="button" className="thumb-button" aria-pressed={x.id === chosen?.id} aria-label={`Use this picture of ${p.name}`}
                            onClick={() => !x.chosen && x.original_url && act.mutate({ run: () => api.choosePicture(x.id) })}>
                            <img src={small(x.cutout_url ?? x.original_url, 128) ?? sizedImage(x.source_url, 128) ?? ""} alt="" loading="lazy" referrerPolicy="no-referrer" />
                          </button>
                        ))}
                      </Group>
                    )}
                    <Group gap="xs">
                      {best?.status === "in_review" && (
                        <Button size="xs" color="teal" component={Link} to={`/review/${productId}?piece=${encodeURIComponent(p.key)}`} leftSection={<IconCheck size={14} aria-hidden />}>Review it</Button>
                      )}
                      {chosen?.origin === "set" && chosen.original_url && (
                        <Button size="xs" variant={chosen.cutout_url ? "default" : "filled"} onClick={() => setEditing({ picture: chosen, make: false })}>{chosen.cutout_url ? "Correct the cut-out" : "Show where it is"}</Button>
                      )}
                      {chosen && (chosen.origin !== "set" || chosen.cutout_url) && (
                        <Button size="xs" loading={act.isPending} disabled={p.state === "making" || !p.size_cm} onClick={() => make(chosen)} leftSection={<IconCube size={14} aria-hidden />}>{p.models.length ? "Make it again" : "Make its model"}</Button>
                      )}
                      <Menu position="bottom-start" withArrow width={300}>
                        <Menu.Target><Button size="xs" variant={photos.length || best ? "default" : "filled"} disabled={!p.size_cm}>{photos.length || best ? "Another way" : "Give it a model"}</Button></Menu.Target>
                        <Menu.Dropdown>
                          <Menu.Item onClick={() => setChoosing({ piece: p, cutOut: false })}>A picture shows it alone…</Menu.Item>
                          <Menu.Item onClick={() => setChoosing({ piece: p, cutOut: true })}>Cut it out of a photo of the set…</Menu.Item>
                          {lent.map((o) => (
                            <Menu.Item key={o.asset_id} onClick={() => act.mutate({ run: () => api.pieceModel(productId, p.key, o.asset_id!), done: "Used. It is fitted to this piece's size and checked." })}>
                              Use the model of “{o.title}”{o.difference !== null && o.difference > 0.01 && ` (size differs ${Math.round(o.difference * 100)} %)`}
                            </Menu.Item>
                          ))}
                          <Menu.Divider />
                          <FileButton accept=".glb,model/gltf-binary" onChange={(file) => file && act.mutate({ run: () => api.uploadModel(productId, file, p.key), done: "Uploaded; it is checked now" })}>
                            {(props) => <Menu.Item {...props} closeMenuOnClick={false} leftSection={<IconUpload size={14} aria-hidden />}>Bring a GLB</Menu.Item>}
                          </FileButton>
                        </Menu.Dropdown>
                      </Menu>
                    </Group>
                    {p.sold_alone.filter((o) => !o.asset_id).slice(0, 2).map((o) => (
                      <Text key={o.product_id} size="xs" c="dimmed">Sold alone as <Anchor component={Link} to={`/products/${o.product_id}`} size="xs">{o.title}</Anchor>, without a model yet. A model made there can be used here.</Text>
                    ))}
                    {!best && p.state !== "making" && <Text size="xs" c="dimmed">No model: the app shows a box with the name “{p.name}”.</Text>}
                  </>
                )}
              </Stack>
            </Paper>
          );
        })}
      </SimpleGrid>
      <Text size="xs" c="dimmed">Chairs that are pushed under a table come out better from their own photo. Side tables that are part of the headboard are one piece with the bed.</Text>

      <Modal opened={!!choosing} onClose={() => setChoosing(null)} size="lg" centered title={choosing?.cutOut ? `Which photo shows “${choosing.piece.name}” best?` : `Which picture shows only “${choosing?.piece.name}”?`}>
        {all.length === 0 && <Center py="lg"><Text size="sm" c="dimmed">No pictures yet: bring them under Pictures.</Text></Center>}
        <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs">
          {all.filter((x) => x.origin !== "set" && !x.error && (choosing?.cutOut ? !!x.original_url : true)).map((x) => (
            <button key={x.id} type="button" className="picture-tile" style={{ padding: 0, cursor: "pointer" }} aria-label="This picture"
              onClick={() => {
                const { piece, cutOut } = choosing!;
                act.mutate({
                  run: () => api.pictureOfPiece(x.id, piece.key, cutOut), done: cutOut ? undefined : "This picture belongs to the piece now",
                  then: (made: Picture) => { setChoosing(null); if (cutOut) setEditing({ picture: made, make: true }); },
                });
              }}>
              <img src={small(x.original_url, 320) ?? sizedImage(x.source_url, 320) ?? ""} alt="" loading="lazy" referrerPolicy="no-referrer" />
            </button>
          ))}
        </SimpleGrid>
        {choosing?.cutOut && all.some((x) => !x.original_url) && <Text size="xs" c="dimmed" mt="xs">Pictures that are not fetched yet are not here: fetch them under Pictures.</Text>}
      </Modal>
      {editing && (
        <CutoutEditor picture={editing.picture} flat={false} onClose={() => setEditing(null)}
          onSaved={() => { setEditing(null); notifications.show({ color: "teal", message: "Saved. Now press “Make its model”." }); refresh(); }} />
      )}
      {splitting && <SplitModel asset={splitting} onClose={() => setSplitting(null)} />}
    </Stack>
  );
}
