// The light file the app loads, from a fitted master GLB.
//
//   node web.mjs web    IN OUT [--triangles 90000] [--texture 2048] [--quality 88]
//   node web.mjs decode IN OUT       the same model without compression, so Python can measure it
//
// Prints one JSON line: triangles, size, the box and the textures of the file it wrote, read back from disk.
//
// The app's server reads a model's size from the POSITION accessors, so they stay plain floats in metres: every node
// transform is applied to the vertices, and neither meshopt nor KHR_mesh_quantization is used. Draco compresses the
// geometry; its accessors keep their float minimum and maximum.
import { readFileSync, statSync, writeFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

import { Logger, NodeIO, getBounds } from '@gltf-transform/core';
import { ALL_EXTENSIONS, EXTTextureWebP, KHRDracoMeshCompression, KHRMeshQuantization } from '@gltf-transform/extensions';
import { dedup, dequantize, flatten, listTextureSlots, prune, simplify, transformMesh, weld } from '@gltf-transform/functions';
import draco3d from 'draco3dgltf';
import { MeshoptSimplifier } from 'meshoptimizer';
import sharp from 'sharp';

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

async function makeLight(doc, { triangles, texture, quality }) {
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
  await lightTextures(doc, texture, quality);
  await doc.transform(prune());
  doc.createExtension(EXTTextureWebP).setRequired(true);
  doc.createExtension(KHRDracoMeshCompression).setRequired(true).setEncoderOptions({
    method: KHRDracoMeshCompression.EncoderMethod.EDGEBREAKER,
    encodeSpeed: 3,
    decodeSpeed: 5,
    quantizationBits: { POSITION: 14, NORMAL: 10, COLOR: 8, TEX_COORD: 12, GENERIC: 12 },
    quantizationVolume: 'scene',
  });
}

/** WebP, at most `side` pixels. One after another, to keep the memory low. */
async function lightTextures(doc, side, quality) {
  for (const t of doc.getRoot().listTextures()) {
    const size = t.getSize();
    if (t.getMimeType() === 'image/webp' && size && Math.max(...size) <= side) continue; // never compressed twice
    const isNormal = listTextureSlots(t).includes('normalTexture');
    const image = await sharp(t.getImage())
      .resize(side, side, { fit: 'inside', withoutEnlargement: true })
      .webp({ quality: isNormal ? Math.max(quality, 92) : quality, smartSubsample: true, effort: 4 })
      .toBuffer();
    t.setImage(new Uint8Array(image)).setMimeType('image/webp');
    if (t.getURI()) t.setURI('');
  }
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
  if (mode === 'web') await makeLight(doc, { triangles: 90000, texture: 2048, quality: 88, ...options });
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
    textures: back.getRoot().listTextures().map((t) => ({ slot: t.getName() || null, type: t.getMimeType(), size: t.getSize() })),
    extensions: back.getRoot().listExtensionsUsed().map((e) => e.extensionName),
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [mode, source, target, ...rest] = process.argv.slice(2);
  const options = {};
  for (let i = 0; i < rest.length; i += 2) options[rest[i].replace(/^--/, '')] = Number(rest[i + 1]);
  try {
    console.log(JSON.stringify(await run(mode, source, target, options)));
  } catch (error) {
    console.error(String(error?.stack ?? error));
    process.exit(1);
  }
}
