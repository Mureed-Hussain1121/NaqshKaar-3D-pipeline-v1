// COPIED from the app: Naqshkaar-FYP/frontend/src/viewer3d/lighting.ts, so a model is judged in the light people will
// see it in. The two repositories share no imports: when the app's light changes, copy the file again (the team guide,
// "When the app's light changes"). Do not adjust values here.
/**
 * The one light of every 3D view: room, house, share page, AR and any model preview.
 *
 * Why it exists: the products' materials are physically based. Their metallic maps often mark fabric and wood as
 * metal, and a metal shows only what it reflects. With lamps alone there is nothing to reflect, so dark furniture
 * turned black. A soft studio around the scene gives every material something to reflect.
 *
 * * The studio is made in code from a few plain boxes and filtered once on the graphics card (PMREM): no download, no
 *   CDN, no image file, so the CSP stays as it is.
 * * `TONE` keeps product colours as the photo has them: the Khronos "neutral" curve is made for product pictures and
 *   leaves mid tones alone, where three's usual film curve greys and darkens them. It also takes off what a matte
 *   surface reflects of the studio, so the studio has to be bright enough: dimmer, and dark fabric sinks into black.
 * * The sun only adds direction, and on a capable computer a soft shadow. The studio does most of the work, so a side
 *   in shade is dim, never black.
 *
 * Pure three.js, no React: `StudioLight.tsx` puts it in a react-three-fiber canvas, AR uses `lightScene` directly.
 */
import * as THREE from 'three';

export const TONE = {
  mapping: THREE.NeutralToneMapping,
  exposure: 1,
} as const;

/** How strongly the studio lights the scene, and the sun on top of it. */
export const LIGHT = {
  studio: 1,
  sun: { name: 'naqshkaar-sun', intensity: 1, position: [4, 8, 4] as [number, number, number], colour: '#fffdfa' },
} as const;

/** A surface of the studio: where it is, how big, and how bright (1 = white paint, more = a lamp). */
export interface StudioPanel {
  at: readonly [number, number, number];
  size: readonly [number, number, number];
  colour: string;
  brightness: number;
}

/**
 * A light room 10 m wide with neutral surfaces, one lamp above and three windows. The brightnesses were solved, not
 * guessed (`e2e/colour-card.spec.ts` measures them): matte paint shows within 8/255 of its own colour on the top, the
 * front and the sides, the back stays readable, white does not burn out, and chrome still has light and dark to reflect.
 */
export const STUDIO: readonly StudioPanel[] = [
  { at: [0, -2.5, 0], size: [10, 0.1, 10], colour: '#e6e2dc', brightness: 0.46 },
  { at: [0, 5, 0], size: [10, 0.1, 10], colour: '#ffffff', brightness: 0.57 },
  { at: [0, 1.25, -5], size: [10, 7.5, 0.1], colour: '#f8f7f5', brightness: 1.28 },
  { at: [0, 1.25, 5], size: [10, 7.5, 0.1], colour: '#f8f7f5', brightness: 1.48 },
  { at: [-5, 1.25, 0], size: [0.1, 7.5, 10], colour: '#f8f7f5', brightness: 1.64 },
  { at: [5, 1.25, 0], size: [0.1, 7.5, 10], colour: '#f8f7f5', brightness: 0.99 },
  { at: [0, 4.8, 0.5], size: [3, 0.1, 2.4], colour: '#ffffff', brightness: 3.13 },
  { at: [1.5, 2, 4.8], size: [4, 2.6, 0.1], colour: '#ffffff', brightness: 1.58 },
  { at: [-4.8, 1.8, 1], size: [0.1, 2.4, 3], colour: '#ffffff', brightness: 1.2 },
  { at: [4.8, 1.8, -1], size: [0.1, 2.4, 3], colour: '#ffffff', brightness: 1.57 },
];

export function buildStudio(): THREE.Scene {
  const studio = new THREE.Scene();
  studio.name = 'naqshkaar-studio';
  for (const panel of STUDIO) {
    const colour = new THREE.Color(panel.colour).multiplyScalar(panel.brightness);
    const box = new THREE.Mesh(
      new THREE.BoxGeometry(...panel.size),
      new THREE.MeshBasicMaterial({ color: colour, side: THREE.DoubleSide, toneMapped: false }),
    );
    box.position.set(...panel.at);
    studio.add(box);
  }
  return studio;
}

function disposeStudio(studio: THREE.Scene): void {
  studio.traverse((o) => {
    if (o instanceof THREE.Mesh) {
      (o.geometry as THREE.BufferGeometry).dispose();
      (o.material as THREE.Material).dispose();
    }
  });
}

/** The studio as an environment map for `renderer`. Call `dispose` when the canvas goes. */
export function makeEnvironment(renderer: THREE.WebGLRenderer): { texture: THREE.Texture; dispose: () => void } {
  const generator = new THREE.PMREMGenerator(renderer);
  const studio = buildStudio();
  const target = generator.fromScene(studio, 0.04);
  disposeStudio(studio);
  generator.dispose();
  return { texture: target.texture, dispose: () => target.dispose() };
}

/**
 * No real metal is dark: iron, the darkest common one, returns more than half the light. A dark "metal" in a generated
 * model is fabric, wood or paint whose metallic map is wrong, and as a metal it has no sheen of its own and turns black.
 * So metalness fades out below this brightness (linear): dark parts are drawn as what they are, chrome and brass stay.
 */
export const DARKEST_METAL = { none: 0.18, full: 0.45 } as const;

const PATCHED = 'naqshkaar-dark-metal';

/** Make a product's materials believable (see DARKEST_METAL). Safe to call twice; size and colours are not touched. */
export function tameMaterials(root: THREE.Object3D): void {
  root.traverse((o) => {
    if (!(o instanceof THREE.Mesh)) return;
    const materials = (Array.isArray(o.material) ? o.material : [o.material]) as THREE.Material[];
    for (const material of materials) {
      if (!(material instanceof THREE.MeshStandardMaterial) || material.userData[PATCHED]) continue;
      material.userData[PATCHED] = true;
      material.onBeforeCompile = (shader) => {
        shader.fragmentShader = shader.fragmentShader.replace(
          '#include <metalnessmap_fragment>',
          `#include <metalnessmap_fragment>
  metalnessFactor *= smoothstep(${DARKEST_METAL.none.toFixed(2)}, ${DARKEST_METAL.full.toFixed(2)},
    max(diffuseColor.r, max(diffuseColor.g, diffuseColor.b)));`,
        );
      };
      material.customProgramCacheKey = () => PATCHED;
      material.needsUpdate = true;
    }
  });
}

/** The soft shadow under a piece: how dark, how far it spreads (m), and how far above the floor it is drawn (m). */
export const SHADOW = { strength: 0.42, spread: 0.22, lift: 0.004 } as const;

/** A piece hanging on a wall has no shadow on the floor; one standing on it has the full one. Pure. */
export function shadowStrength(z0: number): number {
  return SHADOW.strength * Math.max(0, 1 - Math.max(0, z0) / 0.25);
}

/**
 * The shadow of a `width` x `depth` footprint, flat in the XY plane (the plan's axes), centred on the origin. One quad
 * and a few lines of shader: no extra drawing pass, so twelve of them cost a phone nothing. With `outline` (what the
 * model looks like from above, `outline.ts`) it follows the piece itself: an L-shaped sofa has an L-shaped shadow.
 */
export function makeGroundShadow(
  width: number,
  depth: number,
  z0 = 0,
  { outline = null, strength = 1 }: { outline?: THREE.Texture | null; strength?: number } = {},
): THREE.Mesh {
  const { spread } = SHADOW;
  const material = new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    toneMapped: false,
    uniforms: {
      halfSize: { value: new THREE.Vector2(width / 2, depth / 2) },
      spread: { value: spread },
      strength: { value: strength * shadowStrength(z0) },
      outline: { value: outline },
    },
    defines: outline ? { OUTLINE: '' } : {},
    vertexShader: `varying vec2 at; varying vec2 place;
void main() { at = position.xy; place = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: `uniform vec2 halfSize; uniform float spread; uniform float strength; uniform sampler2D outline;
varying vec2 at; varying vec2 place;
void main() {
#ifdef OUTLINE
  float a = strength * smoothstep(0.02, 0.8, texture2D(outline, place).r);
#else
  vec2 d = abs(at) - halfSize + 0.35 * spread;
  float outside = length(max(d, 0.0)) / spread;
  float a = strength * pow(clamp(1.0 - outside, 0.0, 1.0), 1.6);
#endif
  if (a < 0.004) discard;
  gl_FragColor = vec4(0.13, 0.1, 0.08, a);
}`,
  });
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(width + 2 * spread, depth + 2 * spread), material);
  mesh.name = 'ground-shadow';
  mesh.renderOrder = 1;
  mesh.raycast = () => undefined; // never in the way of a click on the floor or the piece
  return mesh;
}

/** The sun, in three.js axes (+Y up). */
export function makeSun(): THREE.DirectionalLight {
  const sun = new THREE.DirectionalLight(LIGHT.sun.colour, LIGHT.sun.intensity);
  sun.name = LIGHT.sun.name;
  sun.position.set(...LIGHT.sun.position);
  return sun;
}

/** Where a room stands, in three.js axes: what the sun's shadow has to cover. */
export interface Ground {
  centre: readonly [number, number, number];
  /** Half of the diagonal, in metres. */
  radius: number;
}

/**
 * Let the sun throw soft shadows over `ground`, or stop it (null). The renderer must have its shadow map switched on;
 * with `autoUpdate` off the shadows are drawn again only when someone asks, so walking through a still room costs
 * nothing extra.
 */
export function aimSun(sun: THREE.DirectionalLight, ground: Ground | null): void {
  sun.castShadow = ground !== null;
  if (!ground) return;
  const { centre, radius } = ground;
  const direction = new THREE.Vector3(...LIGHT.sun.position).normalize();
  sun.target.position.set(...centre);
  sun.position.copy(sun.target.position).addScaledVector(direction, radius * 3);
  sun.target.updateMatrixWorld();
  const { camera } = sun.shadow;
  camera.left = camera.bottom = -radius;
  camera.right = camera.top = radius;
  camera.near = radius;
  camera.far = radius * 5;
  camera.updateProjectionMatrix();
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.radius = 5;
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.02;
}

/** Light a plain three.js scene (AR and the WebXR preview). Returns what to call when the scene goes. */
export function lightScene(scene: THREE.Scene, renderer: THREE.WebGLRenderer): () => void {
  const environment = makeEnvironment(renderer);
  scene.environment = environment.texture;
  scene.environmentIntensity = LIGHT.studio;
  const sun = makeSun();
  scene.add(sun);
  // also over the camera's picture in AR: the curve is part of the materials and does not touch what is behind them
  renderer.toneMapping = TONE.mapping;
  renderer.toneMappingExposure = TONE.exposure;
  return () => {
    scene.environment = null;
    scene.remove(sun);
    environment.dispose();
  };
}
