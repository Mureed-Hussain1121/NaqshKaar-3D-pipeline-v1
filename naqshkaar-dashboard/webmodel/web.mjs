// The light file the app loads, from a fitted master GLB.
//
//   node web.mjs web    IN OUT [--triangles 90000] [--texture 2048] [--surface 1024] [--quality 98] [--uvbits 12]
//   node web.mjs dress  IN OUT --with BEDDING    the light file with bedding in it, as nodes of its own
//   node web.mjs decode IN OUT       the same model without compression, so Python can measure it
//
// The light file says which version of this tool made it (`asset.extras`, the version of package.json): a file of an
// older version is made again, never used. Raise the version whenever the light file would look different.
//
// Prints one JSON line: triangles, size, the box, the textures and how much fine detail the colour kept, of the file it
// wrote, read back from disk.
//
// The app's server reads a model's size from the POSITION accessors, so they stay plain floats in metres: every node
// transform is applied to the vertices, and neither meshopt nor KHR_mesh_quantization is used. Draco compresses the
// geometry; its accessors keep their float minimum and maximum.
import { readFileSync, statSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

import { Logger, NodeIO, getBounds } from '@gltf-transform/core';
import { ALL_EXTENSIONS, EXTTextureWebP, KHRDracoMeshCompression, KHRMeshQuantization } from '@gltf-transform/extensions';
import { dedup, dequantize, flatten, listTextureSlots, mergeDocuments, prune, simplify, transformMesh, unpartition, weld } from '@gltf-transform/functions';
import draco3d from 'draco3dgltf';
import { MeshoptSimplifier } from 'meshoptimizer';
import sharp from 'sharp';

export const VERSION = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')).version;

sharp.cache(false); // one model per process: nothing is ever read twice, and the memory is needed
const DETAIL = 0.9; // the share of the colour's fine detail the light file must keep
const LARGEST_COLOUR = 4 * 1024 ** 2; // bytes: a colour texture never grows beyond this to keep more

async function makeIO() {
  return new NodeIO()
    .setLogger(new Logger(Logger.Verbosity.ERROR))
    .registerExtensions(ALL_EXTENSIONS)
    .registerDependencies({
      'draco3d.decoder': await draco3d.createDecoderModule(),
      'draco3d.encoder': await draco3d.createEncoderModule(),
    });
}

function triangleCount(doc) {
  let n = 0;
  for (const mesh of doc.getRoot().listMeshes())
    for (const p of mesh.listPrimitives())
      if (p.getMode() === 4) n += (p.getIndices() ?? p.getAttribute('POSITION')).getCount() / 3;
  return Math.round(n);
}

/** Put every node's transform into its vertices. Afterwards each mesh sits at the scene's root, untransformed. */
async function bake(doc) {
  await doc.transform(flatten());
  const used = new Set();
  for (const node of doc.getRoot().listNodes()) {
    let mesh = node.getMesh();
    if (!mesh) continue;
    if (used.has(mesh)) {
      // the same mesh shown twice: each copy needs vertices of its own
      const copy = doc.createMesh(mesh.getName());
      for (const p of mesh.listPrimitives()) {
        const q = p.clone();
        for (const name of q.listSemantics()) q.setAttribute(name, q.getAttribute(name).clone());
        copy.addPrimitive(q);
      }
      node.setMesh((mesh = copy));
    }
    used.add(mesh);
  }
  // clone first, transform second: a copy made from an already moved mesh would move twice
  for (const node of doc.getRoot().listNodes()) {
    const mesh = node.getMesh();
    if (!mesh) continue;
    transformMesh(mesh, node.getMatrix());
    node.setTranslation([0, 0, 0]).setRotation([0, 0, 0, 1]).setScale([1, 1, 1]);
  }
}

async function makeLight(doc, { triangles, texture, surface, quality, uvbits }) {
  await MeshoptSimplifier.ready;
  await doc.transform(dequantize(), dedup());
  await bake(doc);
  await doc.transform(prune({ keepAttributes: false }), weld());
  // A small error first. A very uneven surface may need a larger one to get under the target.
  for (const error of [0.002, 0.008, 0.03]) {
    const now = triangleCount(doc);
    if (now <= triangles * 1.1) break;
    await doc.transform(simplify({ simplifier: MeshoptSimplifier, ratio: triangles / now, error }));
  }
  const detail = await lightTextures(doc, texture, surface, quality);
  await doc.transform(prune());
  const about = doc.getRoot().getAsset();
  about.extras = { ...about.extras, naqshkaar_light: VERSION };
  compress(doc, uvbits);
  return detail;
}

function compress(doc, uvbits) {
  doc.createExtension(EXTTextureWebP).setRequired(true);
  doc.createExtension(KHRDracoMeshCompression).setRequired(true).setEncoderOptions({
    method: KHRDracoMeshCompression.EncoderMethod.EDGEBREAKER,
    encodeSpeed: 3,
    decodeSpeed: 5,
    quantizationBits: { POSITION: 14, NORMAL: 10, COLOR: 8, TEX_COORD: uvbits, GENERIC: 12 },
    quantizationVolume: 'scene',
  });
}

/**
 * Bedding laid on a bed: its nodes join the light file's scene under their own names, and the file says what it is shown
 * with, so the app can say that it is not included. The model's shape and pictures stay as they are.
 */
async function dress(doc, bedding, { uvbits }) {
  const scene = doc.getRoot().getDefaultScene() ?? doc.getRoot().listScenes()[0];
  const shownWith = bedding.getRoot().getAsset().extras?.shown_with ?? [];
  mergeDocuments(doc, bedding);
  for (const other of doc.getRoot().listScenes()) {
    if (other === scene) continue;
    for (const node of other.listChildren()) scene.addChild(node);
    other.dispose();
  }
  await doc.transform(unpartition());
  const about = doc.getRoot().getAsset();
  about.extras = { ...about.extras, shown_with: shownWith };
  compress(doc, uvbits);
}

/**
 * The picture's own pixels, at most `side` large: { data, raw } for `sharp(data, { raw })`.
 *
 * Transparency goes in a step of its own, before the resizing, when it means nothing (`solid`). And only width, height
 * and channels are passed on: sharp's `info` also says `premultiplied`, and a picture opened again with that divides red
 * and green by its last channel. That made every brown sofa yellow (2026-12-21).
 */
export async function pixels(image, side, solid) {
  let picture = sharp(image);
  if (solid && (await sharp(image).metadata()).hasAlpha) {
    const { data, info } = await picture.removeAlpha().raw().toBuffer({ resolveWithObject: true });
    picture = sharp(data, { raw: { width: info.width, height: info.height, channels: info.channels } });
  }
  const { data, info } = await picture
    .resize(side, side, { fit: 'inside', withoutEnlargement: true })
    .toColourspace('srgb')
    .raw()
    .toBuffer({ resolveWithObject: true });
  return { data, raw: { width: info.width, height: info.height, channels: info.channels } };
}

/** The fine detail of a picture: how far each pixel is from the mean of its four neighbours. */
async function fineDetail(picture) {
  const { data, info } = await picture.removeAlpha().toColourspace('srgb').raw().toBuffer({ resolveWithObject: true });
  const { width: w, height: h } = info;
  const grey = new Float32Array(w * h);
  for (let i = 0; i < grey.length; i++) grey[i] = 0.299 * data[3 * i] + 0.587 * data[3 * i + 1] + 0.114 * data[3 * i + 2];
  const out = new Float32Array(w * h);
  for (let y = 1; y < h - 1; y++)
    for (let x = 1; x < w - 1; x++) {
      const i = y * w + x;
      out[i] = 4 * grey[i] - grey[i - 1] - grey[i + 1] - grey[i - w] - grey[i + w];
    }
  return out;
}

/**
 * The share of `before`'s fine detail that `after` still has, 0 to 1. The smaller of two numbers: how strong the detail
 * is now, and how much of it is the old detail. Compression noise is as strong as a weave, but it is not the weave.
 */
export function detailKept(before, after) {
  let was = 0, is = 0, same = 0, square = 0; // prettier-ignore
  for (let i = 0; i < before.length; i++) {
    was += Math.abs(before[i]);
    is += Math.abs(after[i]);
    same += before[i] * after[i];
    square += before[i] * before[i];
  }
  if (was / before.length < 0.25) return 1; // a plain surface: nothing to lose
  return Math.max(0, Math.min(1, is / was, same / square));
}

/**
 * WebP, at most `side` pixels, `surface` for metal and roughness, where nobody sees the difference. The colour keeps at
 * least DETAIL of its fine detail: fabric is what suffers first, so a texture that loses more is compressed less. One
 * after another, to keep the memory low. Returns the smallest share of detail a colour texture kept, or null.
 */
async function lightTextures(doc, side, surface, quality) {
  let least = null;
  for (const t of doc.getRoot().listTextures()) {
    const slots = listTextureSlots(t);
    const isColour = slots.includes('baseColorTexture');
    const most = !isColour && slots.length && slots.every((s) => s === 'metallicRoughnessTexture' || s === 'occlusionTexture') ? surface : side;
    const size = t.getSize();
    if (t.getMimeType() === 'image/webp' && size && Math.max(...size) <= most) {
      if (isColour) least = Math.min(least ?? 1, 1); // never compressed twice: as it came
      continue;
    }
    // An opaque file may still carry see-through pixels: they mean nothing, and resizing would blacken their colour.
    const solid = t.listParents().every((m) => m.propertyType !== 'Material' || m.getAlphaMode() === 'OPAQUE');
    const { data, raw } = await pixels(t.getImage(), most, solid);
    const open = () => sharp(data, { raw });
    const encode = (options) => open().webp({ smartSubsample: true, effort: 4, exact: true, ...options }).toBuffer();
    const first = slots.includes('normalTexture') ? Math.max(quality, 92) : quality;
    let image = await encode({ quality: first });
    if (isColour) {
      const before = await fineDetail(open());
      let kept = detailKept(before, await fineDetail(sharp(image)));
      // Very dark or very quiet fabric is lost in WebP's own rounding, whatever its quality: only these keep it.
      for (const options of [{ nearLossless: true, quality: 60 }, { nearLossless: true, quality: 80 }, { lossless: true }]) {
        if (kept >= DETAIL || first < 98) break; // an asked-for lower quality is kept, and reported as it is
        const other = await encode(options);
        if (other.length > LARGEST_COLOUR) break;
        const now = detailKept(before, await fineDetail(sharp(other)));
        if (now > kept) [image, kept] = [other, now];
      }
      least = Math.min(least ?? 1, kept);
    }
    t.setImage(new Uint8Array(image)).setMimeType('image/webp');
    if (t.getURI()) t.setURI('');
  }
  return least;
}

function dropExtension(doc, type) {
  for (const ext of doc.getRoot().listExtensionsUsed()) if (ext.extensionName === type.EXTENSION_NAME) ext.dispose();
}

async function makePlain(doc) {
  await doc.transform(dequantize());
  for (const type of [KHRDracoMeshCompression, KHRMeshQuantization, EXTTextureWebP]) dropExtension(doc, type);
  for (const t of doc.getRoot().listTextures()) {
    if (t.getMimeType() === 'image/png' || t.getMimeType() === 'image/jpeg') continue;
    t.setImage(new Uint8Array(await sharp(t.getImage()).png().toBuffer())).setMimeType('image/png');
  }
}

export async function run(mode, source, target, options = {}) {
  const io = await makeIO();
  const doc = await io.readBinary(new Uint8Array(readFileSync(source)));
  const before = triangleCount(doc);
  let detail = null;
  if (mode === 'web')
    detail = await makeLight(doc, { triangles: 90000, texture: 2048, surface: 1024, quality: 98, uvbits: 12, ...options });
  else if (mode === 'dress') await dress(doc, await io.readBinary(new Uint8Array(readFileSync(options.with))), { uvbits: 12 });
  else if (mode === 'decode') await makePlain(doc);
  else throw new Error(`unknown mode ${mode}`);
  writeFileSync(target, await io.writeBinary(doc));

  const back = await io.readBinary(new Uint8Array(readFileSync(target)));
  const scene = back.getRoot().getDefaultScene() ?? back.getRoot().listScenes()[0];
  const { min, max } = getBounds(scene);
  return {
    triangles_before: before,
    triangles: triangleCount(back),
    bytes: statSync(target).size,
    min,
    max,
    version: back.getRoot().getAsset().extras?.naqshkaar_light ?? null,
    shown_with: back.getRoot().getAsset().extras?.shown_with ?? [],
    detail_kept: detail === null ? null : Math.round(detail * 1000) / 1000,
    textures: back.getRoot().listTextures().map((t) => ({ slot: t.getName() || null, type: t.getMimeType(), size: t.getSize() })),
    extensions: back.getRoot().listExtensionsUsed().map((e) => e.extensionName),
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [mode, source, target, ...rest] = process.argv.slice(2);
  const options = {};
  for (let i = 0; i < rest.length; i += 2) {
    const name = rest[i].replace(/^--/, '');
    options[name] = name === 'with' ? rest[i + 1] : Number(rest[i + 1]);
  }
  try {
    console.log(JSON.stringify(await run(mode, source, target, options)));
  } catch (error) {
    console.error(String(error?.stack ?? error));
    process.exit(1);
  }
}
