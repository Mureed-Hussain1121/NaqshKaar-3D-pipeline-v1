// The 3D viewer (three.js, most of the app's size) is loaded only when a model is shown, so the
// catalogue opens without downloading it.
import { Skeleton } from "@mantine/core";
import { lazy, Suspense } from "react";

import type { PlacedPiece } from "../types";
import type { StageProps, TargetCm } from "./ModelViewer";

const ModelViewer = lazy(() => import("./ModelViewer"));
const Stage = lazy(() => import("./ModelViewer").then((m) => ({ default: m.ModelStage })));
const TheSet = lazy(() => import("./ModelViewer").then((m) => ({ default: m.SetStage })));

export function LazySetStage(props: { placed: PlacedPiece[]; height?: number | string }) {
  return (
    <Suspense fallback={<Skeleton h={props.height ?? 380} radius="md" aria-label="Loading the 3D viewer" />}>
      <TheSet {...props} />
    </Suspense>
  );
}

export default function LazyModelViewer(props: { url: string; target?: TargetCm; fitted?: boolean }) {
  return (
    <Suspense fallback={<Skeleton h={380} radius="md" aria-label="Loading the 3D viewer" />}>
      <ModelViewer {...props} />
    </Suspense>
  );
}

export function LazyModelStage(props: StageProps) {
  return (
    <Suspense fallback={<Skeleton h={props.height ?? 380} radius="md" aria-label="Loading the 3D viewer" />}>
      <Stage {...props} />
    </Suspense>
  );
}
