// 3D preview of a model in the app's own light (appLighting.ts). The pink box is the product's real size from the store
// (width = X, height = Y, depth = Z, front facing +Z, as the engines output).
import { Alert, Group, Stack, Switch, Text } from "@mantine/core";
import { Bounds, Edges, Grid, Html, OrbitControls, useGLTF } from "@react-three/drei";
import { Canvas, useThree } from "@react-three/fiber";
import { Component, Suspense, useEffect, useMemo, useState, type ReactNode } from "react";
import * as THREE from "three";
import dracoWasm from "three/examples/jsm/libs/draco/gltf/draco_decoder.wasm?url";
import dracoGlue from "three/examples/jsm/libs/draco/gltf/draco_wasm_wrapper.js?raw";
import { DRACOLoader } from "three/examples/jsm/loaders/DRACOLoader.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

import { lightScene, makeGroundShadow, tameMaterials } from "../appLighting";
import { IconAlertTriangle } from "../icons";
import type { PlacedPiece } from "../types";

export interface TargetCm { width: number | null; depth: number | null; height: number | null }
export interface PerAxis { width: number; depth: number; height: number }

const complete = (t?: TargetCm): t is PerAxis => !!t && !!t.width && !!t.depth && !!t.height;

// The decoder ships with this page: the dashboard works without the internet, and nothing is asked of a CDN.
let draco: DRACOLoader | null = null;
function dracoLoader(): DRACOLoader {
  draco ??= new DRACOLoader().setDecoderPath("");
  // three 0.170 takes a folder; give it the two files under the names it asks for
  const manager = new THREE.LoadingManager();
  const glue = URL.createObjectURL(new Blob([dracoGlue], { type: "text/javascript" }));
  manager.setURLModifier((url) => (url.endsWith(".wasm") ? dracoWasm : url.endsWith("draco_wasm_wrapper.js") ? glue : url));
  draco.manager = manager;
  return draco;
}
const sharedDraco = dracoLoader();

function Model({ url, fitTo, undo, onExtents }: {
  url: string;
  fitTo: PerAxis | null; // metres
  undo: PerAxis | null; // take this stretch out again: the shape as it was generated
  onExtents: (size: THREE.Vector3) => void;
}) {
  const { scene } = useGLTF(url, false, true, (loader) => {
    loader.setDRACOLoader(sharedDraco as unknown as Parameters<typeof loader.setDRACOLoader>[0]);
  });
  const object = useMemo(() => {
    const copy = scene.clone(true);
    tameMaterials(copy);
    return copy;
  }, [scene]);
  const box = useMemo(() => new THREE.Box3().setFromObject(object), [object]);
  const size = useMemo(() => box.getSize(new THREE.Vector3()), [box]);
  const center = useMemo(() => box.getCenter(new THREE.Vector3()), [box]);
  useEffect(() => onExtents(size), [size, onExtents]);

  const scale = fitTo
    ? new THREE.Vector3(fitTo.width / (size.x || 1), fitTo.height / (size.y || 1), fitTo.depth / (size.z || 1))
    : undo
      ? new THREE.Vector3(1 / undo.width, 1 / undo.height, 1 / undo.depth)
      : new THREE.Vector3(1, 1, 1);
  const shadow = useMemo(() => makeGroundShadow(size.x * scale.x, size.z * scale.z), [size, scale.x, scale.z]);
  // Stand the model on the floor (y = 0), centred on the origin.
  return (
    <>
      <group scale={scale}>
        <primitive object={object} position={[-center.x, -box.min.y, -center.z]} />
      </group>
      <primitive object={shadow} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.004, 0]} />
    </>
  );
}

/** Not cached: a new one comes with every move of a slider. The old one stays until the new one is there. */
function Overlay({ url }: { url: string }) {
  const [shown, setShown] = useState<THREE.Object3D | null>(null);
  useEffect(() => {
    let gone = false;
    new GLTFLoader().loadAsync(url).then(({ scene }) => { if (!gone) { tameMaterials(scene); setShown(scene); } }, () => undefined);
    return () => { gone = true; };
  }, [url]);
  return shown && <primitive object={shown} />;
}

function AppLight() {
  const { gl, scene } = useThree();
  useEffect(() => lightScene(scene, gl), [gl, scene]);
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
      <Html position={[0, 0.01, d / 2 + 0.12]} center zIndexRange={[10, 0]} style={{ pointerEvents: "none" }}>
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

export interface StageProps {
  url: string;
  target?: TargetCm;
  fit?: boolean;
  undo?: PerAxis | null;
  showBox?: boolean;
  height?: number | string;
  onExtents?: (size: THREE.Vector3) => void;
  label?: string;
  /** Another file laid over the model as it stands: the bedding while a person chooses it. */
  overlay?: string | null;
  /** Degrees, as photo_match.py gives them: seen from where the photo was taken. */
  from?: { azimuth: number; elevation: number; fov: number } | null;
}

/** A camera in that direction. How far away does not matter: `Bounds` moves it until the model fills the view. */
function cameraFrom(view: StageProps["from"]): { position: [number, number, number]; fov: number } {
  if (!view) return { position: [1.8, 1.4, 2.2], fov: 45 };
  const a = (view.azimuth * Math.PI) / 180, e = (view.elevation * Math.PI) / 180;
  // far away: `Bounds` keeps the direction to the model's middle, which is above the floor this is measured from
  const far = 500;
  return { position: [far * Math.sin(a) * Math.cos(e), far * Math.sin(e), far * Math.cos(a) * Math.cos(e)], fov: Math.max(8, view.fov) };
}

const ignore = () => undefined;

/** A set as the app places it: every piece with its model and its size box, or a labelled box while it has none. */
export function SetStage({ placed, height }: { placed: PlacedPiece[]; height?: number | string }) {
  return (
    <ViewerBoundary key={placed.map((p) => p.file_url).join()}>
      <div className="viewer lit" style={height ? { height } : undefined} role="img" aria-label={`The set as the app places it: ${placed.map((p) => p.name).join(", ")}. Drag to rotate, scroll to zoom.`}>
        <Canvas camera={{ position: [1.4, 1.6, 2.6], fov: 45 }} dpr={[1, 2]}>
          <AppLight />
          <Suspense fallback={null}>
            <Bounds fit clip observe margin={0.8}>
              {placed.map((p, n) => {
                const [w, d, h] = p.size_m;
                return ( // plan: +y is the back and turns run against the clock, as three.js turns about its upward axis
                  <group key={n} position={[p.x, 0, -p.y]} rotation={[0, (p.turn * Math.PI) / 180, 0]}>
                    {p.file_url ? <Model url={p.file_url} fitTo={null} undo={null} onExtents={ignore} /> : (
                      <>
                        <mesh position={[0, h / 2, 0]}><boxGeometry args={[w * 0.995, h * 0.995, d * 0.995]} /><meshStandardMaterial color="#cbbfae" /></mesh>
                        <Html position={[0, h + 0.08, 0]} center zIndexRange={[10, 0]} style={{ pointerEvents: "none" }}>
                          <span className="piece-label">{p.name}</span>
                        </Html>
                      </>
                    )}
                    <mesh position={[0, h / 2, 0]}><boxGeometry args={[w, h, d]} /><meshBasicMaterial transparent opacity={0} depthWrite={false} /><Edges color="#e64980" /></mesh>
                  </group>
                );
              })}
            </Bounds>
          </Suspense>
          <Grid args={[10, 10]} position={[0, -0.002, 0]} cellSize={0.1} sectionSize={1} fadeDistance={12} infiniteGrid cellColor="#c9c2b8" sectionColor="#a39b90" />
          <OrbitControls makeDefault />
        </Canvas>
      </div>
    </ViewerBoundary>
  );
}

/** The picture itself: the model, its light, its shadow and the size box. */
export function ModelStage({ url, target, fit = false, undo = null, showBox = true, height, onExtents = ignore, label, overlay = null, from = null }: StageProps) {
  const m = complete(target) ? { width: target.width / 100, depth: target.depth / 100, height: target.height / 100 } : null;
  return (
    <ViewerBoundary key={url}>
      <div className="viewer lit" style={height ? { height } : undefined} role="img"
        aria-label={label ?? "3D preview of the generated model. Drag to rotate, scroll to zoom."}>
        <Canvas key={from ? "photo" : "free"} camera={cameraFrom(from)} dpr={[1, 2]}>
          <AppLight />
          <Suspense fallback={null}>
            <Bounds fit clip observe margin={1.2}>
              <Model url={url} fitTo={fit ? m : null} undo={undo} onExtents={onExtents} />
              {m && showBox && <RealSizeBox w={m.width} d={m.depth} h={m.height} />}
            </Bounds>
          </Suspense>
          <Suspense fallback={null}>{overlay && <Overlay url={overlay} />}</Suspense>
          <Grid args={[10, 10]} position={[0, -0.002, 0]} cellSize={0.1} sectionSize={1} fadeDistance={12} infiniteGrid cellColor="#c9c2b8" sectionColor="#a39b90" />
          <OrbitControls makeDefault />
        </Canvas>
      </div>
    </ViewerBoundary>
  );
}

export default function ModelViewer({ url, target, fitted = false }: { url: string; target?: TargetCm; fitted?: boolean }) {
  // `fitted`: the file itself is already at the product's real size (it was checked), so it is
  // shown as it is; otherwise it can be stretched to the size as a preview.
  const hasTarget = complete(target);
  const [fit, setFit] = useState(hasTarget && !fitted);
  const [raw, setRaw] = useState<THREE.Vector3 | null>(null);
  useEffect(() => setRaw(null), [url]);

  return (
    <Stack gap="xs">
      <ModelStage url={url} target={target} fit={fit} onExtents={setRaw} />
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
