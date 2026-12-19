// Correcting a cut-out: brush to bring something back, erase to take something away. For a rug, mirror or picture also
// the four corners used to straighten the photo. Only the outline is sent; the colours always stay the store's.
import { Alert, Button, Group, Loader, Modal, SegmentedControl, Slider, Stack, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";

import { api } from "../api";
import { IconArrowBackUp, IconBrush, IconEraser } from "../icons";
import { editSize, greyToAlpha, toPicture } from "../mask";
import type { Corner, Picture } from "../types";

type Tool = "brush" | "erase" | "corners";
const START: Corner[] = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]];
const load = (url: string) =>
  new Promise<HTMLImageElement>((resolve, reject) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => reject(new Error("The picture could not be loaded"));
    img.src = url;
  });

export default function CutoutEditor({ picture, flat, onClose, onSaved }: {
  picture: Picture; flat: boolean; onClose: () => void; onSaved: () => void;
}) {
  const view = useRef<HTMLCanvasElement>(null);
  const photo = useRef<HTMLImageElement | null>(null);
  const mask = useRef<HTMLCanvasElement | null>(null);
  const history = useRef<ImageData[]>([]);
  const last = useRef<{ x: number; y: number } | null>(null);
  const dragged = useRef<number | null>(null);
  const [tool, setTool] = useState<Tool>("erase");
  const [size, setSize] = useState(40);
  const [corners, setCorners] = useState<Corner[]>(picture.corners ?? START);
  const [cornersMoved, setCornersMoved] = useState(false);
  const [edited, setEdited] = useState(0);
  const [ready, setReady] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const draw = useCallback(() => {
    const canvas = view.current, img = photo.current, m = mask.current;
    const g = canvas?.getContext("2d");
    if (!canvas || !g || !img || !m) return;
    const { width, height } = canvas;
    g.clearRect(0, 0, width, height);
    g.drawImage(m, 0, 0);
    g.globalCompositeOperation = "source-in";
    g.drawImage(img, 0, 0, width, height);
    // what is left out stays faintly visible, so it can be brushed back
    g.globalCompositeOperation = "destination-over";
    g.fillStyle = "rgba(230, 73, 128, 0.35)";
    g.fillRect(0, 0, width, height);
    g.globalAlpha = 0.35;
    g.drawImage(img, 0, 0, width, height);
    g.globalAlpha = 1;
    g.globalCompositeOperation = "source-over";
    if (tool === "corners") {
      const points = corners.map(([x, y]) => [x * width, y * height] as const);
      g.lineWidth = Math.max(2, width / 400);
      g.strokeStyle = "#0c8599";
      g.beginPath();
      points.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
      g.closePath();
      g.stroke();
      g.fillStyle = "#0c8599";
      for (const [x, y] of points) {
        g.beginPath();
        g.arc(x, y, width / 70, 0, 2 * Math.PI);
        g.fill();
      }
    }
  }, [corners, tool]);

  useEffect(() => {
    let current = true;
    if (!picture.original_url || !picture.mask_url) return;
    Promise.all([load(picture.original_url), load(picture.mask_url)])
      .then(([img, grey]) => {
        if (!current || !view.current) return;
        const { width, height } = editSize(img.naturalWidth, img.naturalHeight);
        view.current.width = width;
        view.current.height = height;
        const m = document.createElement("canvas");
        m.width = width;
        m.height = height;
        const g = m.getContext("2d", { willReadFrequently: true })!;
        g.drawImage(grey, 0, 0, width, height);
        const data = g.getImageData(0, 0, width, height);
        greyToAlpha(data.data);
        g.putImageData(data, 0, 0);
        photo.current = img;
        mask.current = m;
        setReady(true);
      })
      .catch((e: Error) => current && setError(e.message));
    return () => { current = false; };
  }, [picture.original_url, picture.mask_url]);
  useEffect(draw, [draw, ready]);

  const at = (e: PointerEvent) => {
    const canvas = view.current!;
    return toPicture({ x: e.clientX, y: e.clientY }, canvas.getBoundingClientRect(), canvas);
  };
  const stroke = (from: { x: number; y: number }, to: { x: number; y: number }, scale: number) => {
    const g = mask.current!.getContext("2d")!;
    g.globalCompositeOperation = tool === "erase" ? "destination-out" : "source-over";
    g.strokeStyle = "#fff";
    g.lineCap = "round";
    g.lineWidth = size / scale; // the brush has the size it has on the screen
    g.beginPath();
    g.moveTo(from.x, from.y);
    g.lineTo(to.x + 0.01, to.y);
    g.stroke();
    draw();
  };
  const down = (e: PointerEvent) => {
    if (!ready || e.button !== 0) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    const p = at(e);
    const { width, height } = view.current!;
    if (tool === "corners") {
      const distances = corners.map(([x, y]) => Math.hypot(x * width - p.x, y * height - p.y));
      dragged.current = distances.indexOf(Math.min(...distances));
      return;
    }
    const g = mask.current!.getContext("2d")!;
    history.current = [...history.current.slice(-9), g.getImageData(0, 0, width, height)];
    setEdited((n) => n + 1);
    last.current = p;
    stroke(p, p, p.scale);
  };
  const move = (e: PointerEvent) => {
    const p = at(e);
    if (dragged.current !== null) {
      const { width, height } = view.current!;
      const point: Corner = [Math.min(1, Math.max(0, p.x / width)), Math.min(1, Math.max(0, p.y / height))];
      setCorners((c) => c.map((old, i) => (i === dragged.current ? point : old)));
      setCornersMoved(true);
    } else if (last.current) {
      stroke(last.current, p, p.scale);
      last.current = p;
    }
  };
  const up = () => { last.current = null; dragged.current = null; };
  const undo = () => {
    const before = history.current.pop();
    if (!before) return;
    mask.current!.getContext("2d")!.putImageData(before, 0, 0);
    setEdited((n) => Math.max(0, n - 1));
    draw();
  };
  const save = async () => {
    setSaving(true);
    try {
      if (edited > 0) {
        const blob = await new Promise<Blob | null>((resolve) => mask.current!.toBlob(resolve, "image/png"));
        if (!blob) throw new Error("The browser could not write the mask");
        await api.saveMask(picture.id, blob);
      }
      if (cornersMoved) await api.saveCorners(picture.id, corners);
      if (!edited && !cornersMoved) await api.acceptPicture(picture.id);
      onSaved();
    } catch (e) {
      notifications.show({ color: "red", title: "Not saved", message: (e as Error).message });
      setSaving(false);
    }
  };

  return (
    <Modal opened onClose={onClose} title="Correct the cut-out" size="80rem" centered>
      <Stack gap="sm">
        {error && <Alert color="red">{error}</Alert>}
        <Group justify="space-between">
          <Group gap="sm">
            <SegmentedControl value={tool} onChange={(v) => setTool(v as Tool)} data={[
              { value: "erase", label: <Group gap={6} wrap="nowrap"><IconEraser size={16} aria-hidden />Erase</Group> },
              { value: "brush", label: <Group gap={6} wrap="nowrap"><IconBrush size={16} aria-hidden />Bring back</Group> },
              ...(flat ? [{ value: "corners", label: "Corners" }] : []),
            ]} />
            {tool !== "corners" && <Slider w={180} min={6} max={160} value={size} onChange={setSize} label={(v) => `${v} px`} aria-label="Brush size" />}
            <Button variant="default" size="xs" leftSection={<IconArrowBackUp size={16} aria-hidden />} disabled={!edited} onClick={undo}>Undo</Button>
          </Group>
          <Text size="sm" c="dimmed">
            {tool === "corners" ? "Drag each corner onto a corner of the product." : "Pink is left out. Keep only the product itself."}
          </Text>
        </Group>
        {!ready && !error && <Loader aria-label="Loading the picture" />}
        <canvas ref={view} className="mask-canvas checker" hidden={!ready} aria-label="The picture with its mask"
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} />
        <Group justify="flex-end">
          <Button variant="default" onClick={onClose}>Cancel</Button>
          <Button onClick={save} loading={saving} disabled={!ready}>{edited || cornersMoved ? "Save" : "It is good as it is"}</Button>
        </Group>
      </Stack>
    </Modal>
  );
}
