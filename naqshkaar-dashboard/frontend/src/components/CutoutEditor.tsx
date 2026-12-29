// Correcting a cut-out: brush to bring something back, erase to take something away, click the object and let the
// computer find its outline, or keep only what is inside a box. For a rug, mirror or picture also the four corners used to
// straighten the photo. Only the outline is sent; the colours always stay the store's.
import { Alert, Button, Checkbox, Group, Loader, Modal, SegmentedControl, Slider, Stack, Text } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useCallback, useEffect, useRef, useState, type PointerEvent } from "react";

import { api } from "../api";
import { IconArrowBackUp, IconBrush, IconClick, IconEraser, IconSquareDashed } from "../icons";
import { editSize, greyToAlpha, toPicture } from "../mask";
import type { Corner, Picture } from "../types";

type Tool = "brush" | "erase" | "corners" | "click" | "box";
type Point = [number, number, boolean];
const START: Corner[] = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]];
const HELP: Record<Tool, string> = {
  click: "Click the product. Click more of it to add, or something else to take it away.",
  box: "Draw a box: everything outside it is left out.",
  erase: "Pink is left out. Keep only the product itself.",
  brush: "Pink is left out. Keep only the product itself.",
  corners: "Drag each corner onto a corner of the product.",
};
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
  const [tool, setTool] = useState<Tool>(picture.mask_url ? "erase" : "click");
  const [points, setPoints] = useState<Point[]>([]);
  const [finding, setFinding] = useState(false);
  const [not, setNot] = useState(false); // the next click names something that does not belong
  const [frame, setFrame] = useState<[number, number, number, number] | null>(null); // the box being drawn, in picture pixels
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
    if (frame) {
      const [x0, y0, x1, y1] = frame;
      g.fillStyle = "rgba(0, 0, 0, 0.45)";
      g.beginPath();
      g.rect(0, 0, width, height);
      g.rect(x1, y0, x0 - x1, y1 - y0); // the other way round: a hole
      g.fill("evenodd");
      g.lineWidth = Math.max(2, width / 500);
      g.strokeStyle = "#fff";
      g.strokeRect(x0, y0, x1 - x0, y1 - y0);
    }
    if (tool === "click") {
      for (const [x, y, good] of points) {
        g.beginPath();
        g.arc(x * width, y * height, width / 110, 0, 2 * Math.PI);
        g.fillStyle = good ? "#0ca678" : "#e03131";
        g.fill();
        g.lineWidth = Math.max(2, width / 700);
        g.strokeStyle = "#fff";
        g.stroke();
      }
    }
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
  }, [corners, tool, frame, points]);

  useEffect(() => {
    let current = true;
    if (!picture.original_url) return;
    Promise.all([load(picture.original_url), picture.mask_url ? load(picture.mask_url) : null])
      .then(([img, grey]) => {
        if (!current || !view.current) return;
        const { width, height } = editSize(img.naturalWidth, img.naturalHeight);
        view.current.width = width;
        view.current.height = height;
        const m = document.createElement("canvas");
        m.width = width;
        m.height = height;
        const g = m.getContext("2d", { willReadFrequently: true })!;
        if (grey) {
          g.drawImage(grey, 0, 0, width, height);
          const data = g.getImageData(0, 0, width, height);
          greyToAlpha(data.data);
          g.putImageData(data, 0, 0);
        }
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
  const remember = () => {
    const { width, height } = view.current!;
    history.current = [...history.current.slice(-9), mask.current!.getContext("2d")!.getImageData(0, 0, width, height)];
    setEdited((n) => n + 1);
  };
  /** The outline of everything clicked so far. It takes the place of the outline that was there. */
  const find = async (next: Point[]) => {
    const { width, height } = view.current!;
    const g = mask.current!.getContext("2d")!;
    setFinding(true);
    try {
      const grey = await createImageBitmap(await api.outline(picture.id, next, null));
      if (!points.length) remember();
      const found = document.createElement("canvas");
      found.width = width;
      found.height = height;
      const f = found.getContext("2d")!;
      f.drawImage(grey, 0, 0, width, height);
      const data = f.getImageData(0, 0, width, height);
      greyToAlpha(data.data);
      g.putImageData(data, 0, 0); // what was clicked is the whole product
      setPoints(next);
    } catch (e) {
      notifications.show({ color: "orange", message: (e as Error).message, autoClose: 10000 });
    }
    setFinding(false);
  };
  const down = (e: PointerEvent) => {
    if (!ready || finding || e.button !== 0) return;
    if (tool === "click") {
      const p = at(e);
      const { width, height } = view.current!;
      const x = p.x / width, y = p.y / height;
      if (x < 0 || y < 0 || x > 1 || y > 1) return;
      void find([...points, [x, y, !(not || e.shiftKey)]]);
      return;
    }
    if (tool === "box") {
      e.currentTarget.setPointerCapture(e.pointerId);
      const p = at(e);
      setFrame([p.x, p.y, p.x, p.y]);
      return;
    }
    e.currentTarget.setPointerCapture(e.pointerId);
    const p = at(e);
    const { width, height } = view.current!;
    if (tool === "corners") {
      const distances = corners.map(([x, y]) => Math.hypot(x * width - p.x, y * height - p.y));
      dragged.current = distances.indexOf(Math.min(...distances));
      return;
    }
    remember();
    last.current = p;
    stroke(p, p, p.scale);
  };
  const move = (e: PointerEvent) => {
    const p = at(e);
    if (frame) {
      setFrame([frame[0], frame[1], Math.min(view.current!.width, Math.max(0, p.x)), Math.min(view.current!.height, Math.max(0, p.y))]);
      return;
    }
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
  const up = () => {
    last.current = null;
    dragged.current = null;
    if (!frame) return;
    const [x0, x1] = [frame[0], frame[2]].sort((a, b) => a - b), [y0, y1] = [frame[1], frame[3]].sort((a, b) => a - b);
    setFrame(null);
    if (x1 - x0 < 12 || y1 - y0 < 12) return; // a slip, not a box
    remember();
    const g = mask.current!.getContext("2d")!;
    const inside = g.getImageData(x0, y0, x1 - x0, y1 - y0);
    g.clearRect(0, 0, view.current!.width, view.current!.height);
    g.putImageData(inside, x0, y0);
    draw();
  };
  const undo = () => {
    const before = history.current.pop();
    if (!before) return;
    mask.current!.getContext("2d")!.putImageData(before, 0, 0);
    setEdited((n) => Math.max(0, n - 1));
    setPoints([]);
    draw();
  };
  const save = async () => {
    setSaving(true);
    try {
      if (edited > 0) {
        const blob = await new Promise<Blob | null>((resolve) => mask.current!.toBlob(resolve, "image/png"));
        if (!blob) throw new Error("The browser could not write the mask");
        await api.saveMask(picture.id, blob, picture.mask_version);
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
            <SegmentedControl value={tool} onChange={(v) => { setTool(v as Tool); setPoints([]); }} data={[
              { value: "click", label: <Group gap={6} wrap="nowrap"><IconClick size={16} aria-hidden />Click the object</Group> },
              { value: "box", label: <Group gap={6} wrap="nowrap"><IconSquareDashed size={16} aria-hidden />Keep only this box</Group> },
              { value: "erase", label: <Group gap={6} wrap="nowrap"><IconEraser size={16} aria-hidden />Erase</Group> },
              { value: "brush", label: <Group gap={6} wrap="nowrap"><IconBrush size={16} aria-hidden />Bring back</Group> },
              ...(flat ? [{ value: "corners", label: "Corners" }] : []),
            ]} />
            {tool === "click" && <Checkbox size="sm" label="The next click is not part of it" checked={not} onChange={(e) => setNot(e.currentTarget.checked)} />}
            {(tool === "erase" || tool === "brush") && <Slider w={180} min={6} max={160} value={size} onChange={setSize} label={(v) => `${v} px`} aria-label="Brush size" />}
            <Button variant="default" size="xs" leftSection={<IconArrowBackUp size={16} aria-hidden />} disabled={!edited} onClick={undo}>Undo</Button>
          </Group>
          <Text size="sm" c="dimmed">
            {finding ? "Finding the outline…" : HELP[tool]}
          </Text>
        </Group>
        {!ready && !error && <Loader aria-label="Loading the picture" />}
        <canvas ref={view} className="mask-canvas checker" hidden={!ready} aria-label="The picture with its mask"
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up} />
        <Group justify="flex-end">
          <Button variant="default" onClick={onClose}>Cancel</Button>
          <Button onClick={save} loading={saving} disabled={!ready || finding || (!edited && !cornersMoved && !picture.mask_url)}>{edited || cornersMoved ? "Save" : "It is good as it is"}</Button>
        </Group>
      </Stack>
    </Modal>
  );
}
