// 3D preview of a generated model. The pink box is the product's real size from the store
// (width = X, height = Y, depth = Z, front facing +Z, as the engines output).
//
// A raw engine model has no real scale yet (TRELLIS outputs about one unit across); the scale check
// that resizes the file itself comes later. "Show at the product's real size" previews that: it
// stretches the model to the store's W x D x H so you can judge proportions now.
import { Alert, Group, Stack, Switch, Text } from "@mantine/core";
import { Bounds, Edges, Grid, Html, OrbitControls, useGLTF } from "@react-three/drei";
import { Canvas, useThree } from "@react-three/fiber";
import { IconAlertTriangle } from "../icons";
import { Component, Suspense, useEffect, useMemo, useState, type ReactNode } from "react";
import * as THREE from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

export interface TargetCm { width: number | null; depth: number | null; height: number | null }

const complete = (t?: TargetCm): t is { width: number; depth: number; height: number } =>
  !!t && !!t.width && !!t.depth && !!t.height;

function Model({ url, fitTo, onExtents }: {
  url: string;
  fitTo: { width: number; depth: number; height: number } | null; // metres
  onExtents: (size: THREE.Vector3) => void;
}) {
  const { scene } = useGLTF(url);
  const object = useMemo(() => scene.clone(true), [scene]);
  const box = useMemo(() => new THREE.Box3().setFromObject(object), [object]);
  const size = useMemo(() => box.getSize(new THREE.Vector3()), [box]);
  const center = useMemo(() => box.getCenter(new THREE.Vector3()), [box]);
  useEffect(() => onExtents(size), [size, onExtents]);

  const scale = fitTo
    ? new THREE.Vector3(fitTo.width / (size.x || 1), fitTo.height / (size.y || 1), fitTo.depth / (size.z || 1))
    : new THREE.Vector3(1, 1, 1);
  // Stand the model on the floor (y = 0), centred on the origin.
  return (
    <group scale={scale}>
      <primitive object={object} position={[-center.x, -box.min.y, -center.z]} />
    </group>
  );
}

// glTF materials default to fully metallic, and a metal shows only what it reflects: with nothing
// around it, it renders nearly black. A neutral room, built in code (nothing is downloaded), gives it
// something to reflect, the standard lighting of model viewers.
function NeutralEnvironment() {
  const { gl, scene } = useThree();
  useEffect(() => {
    const pmrem = new THREE.PMREMGenerator(gl);
    const environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    scene.environment = environment;
    return () => {
      scene.environment = null;
      environment.dispose();
      pmrem.dispose();
    };
  }, [gl, scene]);
  return null;
}

function RealSizeBox({ w, d, h }: { w: number; d: number; h: number }) {
  return (
    <group>
      <mesh position={[0, h / 2, 0]}>
        <boxGeometry args={[w, h, d]} />
        <meshBasicMaterial transparent opacity={0} depthWrite={false} />
        <Edges color="#e64980" />
      </mesh>
      <Html position={[0, 0.01, d / 2 + 0.12]} center style={{ pointerEvents: "none" }}>
        <span style={{ font: "600 11px system-ui", color: "#e64980", background: "rgba(255,255,255,.9)", padding: "1px 6px", borderRadius: 8 }}>
          front
        </span>
      </Html>
    </group>
  );
}

class ViewerBoundary extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(e: Error) {
    return { error: e.message };
  }
  render() {
    if (this.state.error) {
      return (
        <Alert color="red" icon={<IconAlertTriangle aria-hidden />} title="This model could not be shown">
          {this.state.error}
        </Alert>
      );
    }
    return this.props.children;
  }
}

export default function ModelViewer({ url, target, fitted = false }: { url: string; target?: TargetCm; fitted?: boolean }) {
  // `fitted`: the file itself is already at the product's real size (it was checked), so it is
  // shown as it is; otherwise it can be stretched to the size as a preview.
  const hasTarget = complete(target);
  const [fit, setFit] = useState(hasTarget && !fitted);
  const [raw, setRaw] = useState<THREE.Vector3 | null>(null);
  useEffect(() => setRaw(null), [url]);
  const m = hasTarget ? { width: target.width / 100, depth: target.depth / 100, height: target.height / 100 } : null;

  return (
    <Stack gap="xs">
      <ViewerBoundary>
        <div className="viewer" role="img" aria-label="3D preview of the generated model. Drag to rotate, scroll to zoom.">
          <Canvas camera={{ position: [1.8, 1.4, 2.2], fov: 45 }} dpr={[1, 2]}>
            <NeutralEnvironment />
            <hemisphereLight args={["#ffffff", "#8a8a8a", 0.6]} />
            <directionalLight position={[3, 5, 4]} intensity={1.2} />
            <Suspense fallback={null}>
              <Bounds fit clip observe margin={1.25}>
                <Model url={url} fitTo={fit ? m : null} onExtents={setRaw} />
                {m && <RealSizeBox w={m.width} d={m.depth} h={m.height} />}
              </Bounds>
            </Suspense>
            <Grid args={[10, 10]} cellSize={0.1} sectionSize={1} fadeDistance={12} infiniteGrid cellColor="#999" sectionColor="#666" />
            <OrbitControls makeDefault />
          </Canvas>
        </div>
      </ViewerBoundary>
      <Group justify="space-between" gap="xs">
        {fitted ? (
          <Text size="xs" c="dimmed">Shown as checked: the file is at the product's real size.</Text>
        ) : hasTarget ? (
          <Switch
            size="sm"
            checked={fit}
            onChange={(e) => setFit(e.currentTarget.checked)}
            label="Show at the product's real size"
          />
        ) : (
          <Text size="xs" c="orange">The product has no complete size, so it cannot be shown at real size.</Text>
        )}
        <Text size="xs" c="dimmed">
          <span style={{ color: "#e64980", fontWeight: 700 }}>Pink box</span> = size from the store
          {raw && ` · file: ${raw.x.toFixed(2)} × ${raw.z.toFixed(2)} × ${raw.y.toFixed(2)} ${fitted ? "m" : "units"}`}
        </Text>
      </Group>
    </Stack>
  );
}
