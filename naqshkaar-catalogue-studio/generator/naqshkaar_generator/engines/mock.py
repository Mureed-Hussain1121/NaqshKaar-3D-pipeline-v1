"""Mock engine: a box with the product photo on its front face. CPU only.

Use it to test the whole studio pipeline (queue → worker → qualification →
review) on any laptop before setting up a GPU engine.

For a protocol 2 job it behaves like a real engine does: the model comes out about 1 unit across, not at the listed size,
each candidate (seed) has slightly other proportions, and a score and a light file come with it. The parameter
`mock_fault` makes something go wrong on purpose, so every check and every screen can be tried:

    stretch        10 % too wide: the reviewer has to compare both shapes
    wrong_shape    40 % too wide: refused, the next candidate or picture is tried
    wrong_shape_first   only the first candidate has the wrong shape
    metal          the fabric is marked as metal
    floating       a piece of the surroundings floats beside the product
    black          painted black
    fail_first     the first candidate fails
"""
from __future__ import annotations

import time

import numpy as np

from .base import Engine, EngineResult, JobContext


class MockEngine(Engine):
    code = "mock"
    needs_gpu = False

    def available(self):
        try:
            import trimesh  # noqa: F401
        except ImportError:
            return False, "pip install trimesh pillow"
        return True, "ok"

    def generate(self, ctx: JobContext) -> EngineResult:
        import trimesh
        from PIL import Image

        ctx.step(10, "mock: reading image")
        img = Image.open(ctx.inputs[0].path)
        if ctx.inputs[0].role == "cutout":
            return self._candidate(ctx, img)
        img = img.convert("RGB")
        dims = ctx.target_dimensions_m or {}
        w = dims.get("width") or 1.0
        d = dims.get("depth") or 0.6
        h = dims.get("height") or (w * img.height / img.width)

        delay = float(ctx.param("delay_seconds", 3))
        for n in range(4):
            time.sleep(delay / 4)
            ctx.step(20 + n * 15, f"mock: building ({n + 1}/4)")

        # Body: a box in the photo's average colour.
        body = trimesh.creation.box(extents=[w, h, d])
        body.apply_translation([0, h / 2, 0])
        avg = np.array(img.resize((1, 1)).getpixel((0, 0)) + (255,), dtype=np.uint8)
        body.visual.vertex_colors = np.tile(avg, (len(body.vertices), 1))

        # Front face (+Z): a textured quad slightly in front of the box.
        z = d / 2 + 1e-4
        verts = np.array([[-w / 2, 0, z], [w / 2, 0, z], [w / 2, h, z], [-w / 2, h, z]])
        faces = np.array([[0, 1, 2], [0, 2, 3]])
        uv = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=float)
        front = trimesh.Trimesh(vertices=verts, faces=faces, process=False)
        front.visual = trimesh.visual.TextureVisuals(uv=uv, image=img)

        scene = trimesh.Scene([body, front])
        out = ctx.work_dir / "mock.glb"
        out.write_bytes(scene.export(file_type="glb"))
        ctx.step(95, "mock: exported GLB")
        return EngineResult(out, {"engine_version": "mock-1"})

    def _candidate(self, ctx: JobContext, cutout) -> EngineResult:
        import trimesh
        from PIL import Image

        fault, number = ctx.param("mock_fault"), ctx.candidate
        if fault == "fail_first" and number == 0:
            raise RuntimeError("mock: this candidate was told to fail")
        if fault == "wrong_shape_first":
            fault = "wrong_shape" if number == 0 else None
        time.sleep(float(ctx.param("delay_seconds", 3)) / 4)
        ctx.step(40, "mock: building")
        rgba = cutout.convert("RGBA").crop(cutout.convert("RGBA").getchannel("A").getbbox())
        average = np.array(rgba.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))[:3])
        side = Image.new("RGB", rgba.size, tuple(int(v) for v in average))
        side.paste(rgba, mask=rgba.getchannel("A"))
        if fault == "black":
            side = Image.new("RGB", rgba.size, (4, 4, 5))
        side = side.resize((1024, 1024))

        dims = ctx.target_dimensions_m or {}
        size = np.array([dims.get("width") or 1.0, dims.get("height") or 0.8, dims.get("depth") or 0.6])
        size[0] *= {"stretch": 1.10, "wrong_shape": 1.40}.get(fault, 1.0 + 0.01 * ((int(ctx.param("seed", 1)) - 1) % 5))
        size /= size.max()  # an engine does not know metres

        def box(extents, at, image):
            part = trimesh.creation.box(extents=extents)
            part = trimesh.Trimesh(*_split(part), process=False)
            uv = (part.vertices[:, :2] - part.vertices[:, :2].min(axis=0)) / np.ptp(part.vertices[:, :2], axis=0)
            part.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.material.PBRMaterial(
                baseColorTexture=image, metallicFactor=1.0 if fault == "metal" else 0.0, roughnessFactor=0.8))
            part.apply_translation(at)
            return part

        # a seat on four legs, so there is something to see from every side
        leg = 0.15 * size[1]
        parts = [box([size[0], size[1] - leg, size[2]], [0, leg + (size[1] - leg) / 2, 0], side)]
        thick = 0.06 * min(size[0], size[2])
        for x in (-1, 1):
            for z in (-1, 1):
                parts.append(box([thick, leg * 1.02, thick],
                                 [x * (size[0] - thick) / 2, leg * 0.51, z * (size[2] - thick) / 2], side))
        if fault == "floating":
            parts.append(box([0.3 * size[0], 0.3 * size[1], 0.3 * size[2]], [size[0], size[1] * 0.8, 0], side))
        out = ctx.work_dir / "mock.glb"
        out.write_bytes(trimesh.Scene(parts).export(file_type="glb"))
        ctx.step(95, "mock: exported GLB")
        web = ctx.work_dir / "mock.web.glb"
        web.write_bytes(out.read_bytes())  # already light
        return EngineResult(out, {"engine_version": "mock-2", "seed": ctx.param("seed", 1)}, web_path=web,
                            scores={"engine_confidence": round(0.9 - 0.1 * number, 2)})


def _split(mesh):
    """The box with every corner doubled per face, so each face has a texture of its own."""
    return mesh.vertices[mesh.faces].reshape(-1, 3), np.arange(len(mesh.faces) * 3).reshape(-1, 3)
