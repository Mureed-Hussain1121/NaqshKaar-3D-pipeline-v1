// The 3D viewer (three.js, most of the app's size) is loaded only when a model is shown, so the
// catalogue opens without downloading it.
import { Skeleton } from "@mantine/core";
import { lazy, Suspense } from "react";

import type { TargetCm } from "./ModelViewer";

const ModelViewer = lazy(() => import("./ModelViewer"));

export default function LazyModelViewer(props: { url: string; target?: TargetCm; fitted?: boolean }) {
  return (
    <Suspense fallback={<Skeleton h={380} radius="md" aria-label="Loading the 3D viewer" />}>
      <ModelViewer {...props} />
    </Suspense>
  );
}
