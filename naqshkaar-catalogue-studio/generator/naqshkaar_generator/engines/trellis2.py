"""TRELLIS.2 (microsoft/TRELLIS.2, MIT), checked against its main branch of 2026-06-05 (75fbf01).

One cut-out in, one GLB with PBR textures out. Written for a 16 GB card in a computer with 16 GB of main memory:

* Nothing is loaded that the chosen mode does not use. TRELLIS.2's own loader reads all eight networks and a background
  remover into main memory first. Here each network goes from disk straight to the graphics card when its stage starts
  and leaves when it ends. The background remover (its licence forbids commercial use) is never loaded: the dashboard
  sends a cut-out.
* The first stage is cheap and decides the proportions. Twelve rough shapes are made, measured against the listed width,
  depth and height (a quarter turn is allowed), and only the best ones are finished: candidate 0 gets the best, 1 the next.
* Every setting, seed, score and the memory of each stage is sent along with the model.
* Several photos of one product: `several_pictures` is None (one picture), "cycle" or "route" (several.py).

The texture keeps transparency in its alpha channel but the file says OPAQUE: the dashboard decides about glass.
o_voxel's baking uses nvdiffrast, whose licence allows research and evaluation only (docs/GPU_WORKER_SETUP.md).

Setup (see generator/envs/trellis2.sh):
    TRELLIS2_REPO=/path/to/TRELLIS.2
    TRELLIS2_MODEL=microsoft/TRELLIS.2-4B   (default; a folder works too)
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from ..memory import GB, Stages
from ..picture import prepare
from . import several
from .base import Engine, EngineResult, EngineUnavailable, JobContext, add_to_path, free_gpu_memory, repo_path

CHECKED_AGAINST = "75fbf01"
FINE_GRID = 64  # the first stage's own grid: rough shapes are measured on it

#: mode: the shape networks in the order they run, the texture network, the grid the shape starts from, the resolution
MODES: dict[str, tuple[tuple[str, ...], str, int, int]] = {
    "512": (("shape_slat_flow_model_512",), "tex_slat_flow_model_512", 32, 512),
    "1024": (("shape_slat_flow_model_1024",), "tex_slat_flow_model_1024", 64, 1024),
    "1024_cascade": (("shape_slat_flow_model_512", "shape_slat_flow_model_1024"), "tex_slat_flow_model_1024", 32, 1024),
    "1536_cascade": (("shape_slat_flow_model_512", "shape_slat_flow_model_1024"), "tex_slat_flow_model_1024", 32, 1536),
}
DEFAULTS: dict[str, Any] = {
    "pipeline_type": "1024_cascade", "rough_shapes": 12, "texture_size": 4096, "decimation_target": 500000,
    "max_num_tokens": 49152, "several_pictures": None,
    # None: what the model's own pipeline.json says (12 steps; guidance 7.5, 7.5 and 1.0)
    "ss_steps": None, "ss_guidance": None, "shape_steps": None, "shape_guidance": None, "tex_steps": None,
    "tex_guidance": None,
}


def proportions(extent: tuple[float, float, float], size: tuple[float, float, float]) -> tuple[float, bool]:
    """How unevenly a shape (width, depth, height in any unit) must be stretched to the listed size, 1.0 = not at all,
    and whether a quarter turn makes it fit better."""
    if min(extent) <= 0:
        return float("inf"), False

    def stretch(width: float, depth: float) -> float:
        factors = (size[0] / width, size[1] / depth, size[2] / extent[2])
        return max(factors) / min(factors)

    straight, turned = stretch(extent[0], extent[1]), stretch(extent[1], extent[0])
    return (turned, True) if turned < straight else (straight, False)


class OnDemand:
    """Stands in for one network. It is read from disk to the graphics card when TRELLIS.2 moves it there or first uses
    it, and dropped when TRELLIS.2 moves it back (``low_vram`` does both around every stage)."""

    def __init__(self, load: Callable[[], Any], args: dict[str, Any]) -> None:
        object.__setattr__(self, "_own", {"load": load, "args": args, "net": None, "held": False, "set": {}, "dress": None})

    def dress(self, change: Callable[[Any], None] | None) -> None:
        """Called with the network each time it was read. It goes with the network: the next one is plain again."""
        self._own["dress"] = change

    def to(self, *_: Any) -> OnDemand:
        own = self._own
        if own["net"] is None:
            own["net"] = own["load"]()
            for name, value in own["set"].items():
                setattr(own["net"], name, value)
            if own["dress"] is not None:
                own["dress"](own["net"])
        return self

    def cpu(self) -> OnDemand:
        if not self._own["held"]:
            self.drop()
        return self

    def hold(self, held: bool) -> None:
        """Keep it between uses: the first stage runs twelve times in a row."""
        self._own["held"] = held
        if not held:
            self.drop()

    def drop(self) -> None:
        if self._own["net"] is not None:
            self._own["net"] = None
            free_gpu_memory()

    @property
    def on_gpu(self) -> bool:
        return self._own["net"] is not None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.to()._own["net"](*args, **kwargs)

    def __getitem__(self, _: int) -> OnDemand:  # sample_tex_slat asks flow_model[0] when it is not an nn.Module
        return self

    def __getattr__(self, name: str) -> Any:
        own = object.__getattribute__(self, "_own")
        if own["net"] is None and name in own["args"]:  # resolution, in_channels: known without the weights
            return own["args"][name]
        return getattr(self.to()._own["net"], name)

    def __setattr__(self, name: str, value: Any) -> None:
        self._own["set"][name] = value
        if self._own["net"] is not None:
            setattr(self._own["net"], name, value)


@dataclass
class Prepared:
    """What every candidate of one job shares: the picture as the networks see it, and the ranked rough shapes."""

    key: tuple
    cond: dict[int, Any]
    rough: list[dict[str, Any]] = field(default_factory=list)  # best first; "coords" is not sent to the dashboard
    stages: list[dict[str, Any]] = field(default_factory=list)
    pictures: int = 1
    views: dict[int, list[Any]] = field(default_factory=dict)  # resolution -> each picture's features, the main one first
    way: str | None = None  # how several pictures are used; None with one picture
    fell_back: str | None = None  # why `route` was given up for `cycle`
    router: Any = None  # of the first stage, whose networks are read once for all rough shapes


class Trellis2Engine(Engine):
    code = "trellis2"

    def __init__(self) -> None:
        super().__init__()
        self.pipe: Any = None
        self.prepared: Prepared | None = None

    def available(self):
        try:
            add_to_path(repo_path("TRELLIS2_REPO", "Clone https://github.com/microsoft/TRELLIS.2 and run setup.sh."))
        except EngineUnavailable as exc:
            return False, str(exc)
        return True, "ok"

    # ------------------------------------------------------------------ loading
    @staticmethod
    def _file(where: str) -> Path:
        """``owner/repo/path/in/repo`` on Hugging Face, or a file on this computer."""
        if os.path.exists(where):
            return Path(where)
        from huggingface_hub import hf_hub_download

        owner, repo, *rest = where.split("/")
        return Path(hf_hub_download(f"{owner}/{repo}", "/".join(rest)))

    def load(self):
        """Everything but the weights: only small files are read here."""
        os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")
        add_to_path(repo_path("TRELLIS2_REPO", ""))
        from trellis2.pipelines import Trellis2ImageTo3DPipeline, samplers

        root = os.environ.get("TRELLIS2_MODEL", "microsoft/TRELLIS.2-4B").rstrip("/")
        args = json.loads(self._file(f"{root}/pipeline.json").read_text(encoding="utf-8"))["args"]
        networks = {}
        for name, path in args["models"].items():
            try:
                config = self._file(f"{root}/{path}.json")
                path = f"{root}/{path}"
            except Exception:  # noqa: BLE001 - a network from another repository, as in TRELLIS.2's own loader
                config = self._file(f"{path}.json")
            about = json.loads(config.read_text(encoding="utf-8"))
            networks[name] = OnDemand(lambda p=path, a=about: self._network(p, a), about["args"])
        stage = {s: args[f"{s}_sampler"] for s in ("sparse_structure", "shape_slat", "tex_slat")}
        pipe = Trellis2ImageTo3DPipeline(models=None)
        pipe.models = networks
        for name, about in stage.items():
            setattr(pipe, f"{name}_sampler", getattr(samplers, about["name"])(**about["args"]))
            setattr(pipe, f"{name}_sampler_params", about["params"])
        pipe.shape_slat_normalization = args["shape_slat_normalization"]
        pipe.tex_slat_normalization = args["tex_slat_normalization"]
        pipe.pbr_attr_layout = {"base_color": slice(0, 3), "metallic": slice(3, 4), "roughness": slice(4, 5),
                                "alpha": slice(5, 6)}
        pipe.default_pipeline_type = args.get("default_pipeline_type", "1024_cascade")
        pipe.image_cond_model = pipe.rembg_model = None
        pipe.low_vram = True  # TRELLIS.2 then moves each network to the card and back: OnDemand reads and drops it
        pipe._device = _cuda_device()
        self.pipe, self.cond_args = pipe, args["image_cond_model"]
        self.loaded = True

    def _network(self, path: str, about: dict[str, Any]) -> Any:
        """One network, built on the graphics card and filled from disk: it never exists in main memory."""
        import torch
        from safetensors.torch import load_file
        from trellis2 import models

        weights = self._file(f"{path}.safetensors")
        self.stages.check(f"loading {Path(path).name}", 1.0 + 2 * weights.stat().st_size / GB)
        try:
            with torch.device("cuda"):
                net = getattr(models, about["name"])(**about["args"])
            result = net.load_state_dict(load_file(str(weights), device="cuda"), strict=False)
            known = {name for name, _ in net.named_parameters()}
            if missing := known & set(result.missing_keys):  # random numbers instead of weights: never run on that
                raise ValueError(f"{Path(path).name}: {len(missing)} weights are not in the file")
        except (TypeError, NotImplementedError) as exc:  # a network that cannot be built on the card: the slower way
            self.say(f"{Path(path).name} is loaded through main memory ({exc})")
            net = models.from_pretrained(path).to(torch.device("cuda"))
        net.eval()
        return net

    def unload(self):
        self.pipe = self.prepared = None
        super().unload()

    # ------------------------------------------------------------------ settings
    @staticmethod
    def settings(ctx: JobContext) -> dict[str, Any]:
        out = {name: ctx.param(name, default) for name, default in DEFAULTS.items()}
        if out["pipeline_type"] not in MODES:
            raise ValueError(f"pipeline_type must be one of {', '.join(MODES)}")
        if out["several_pictures"] not in several.WAYS:
            raise ValueError(f"several_pictures must be empty or one of {', '.join(w for w in several.WAYS if w)}")
        out["rough_shapes"] = max(1, min(48, int(out["rough_shapes"])))
        return out

    def _sampler(self, settings: dict[str, Any], short: str, name: str) -> dict[str, Any]:
        """The settings of one stage, as they are really used, written back for the record."""
        base = getattr(self.pipe, f"{name}_sampler_params")
        steps, guidance = settings[f"{short}_steps"], settings[f"{short}_guidance"]
        out = {"steps": int(base["steps"] if steps is None else steps),
               "guidance_strength": float(base["guidance_strength"] if guidance is None else guidance)}
        settings[f"{short}_steps"], settings[f"{short}_guidance"] = out["steps"], out["guidance_strength"]
        return out

    # ------------------------------------------------------------------ one job
    def _prepare(self, ctx: JobContext, settings: dict[str, Any], seed: int) -> Prepared:
        import torch
        from PIL import Image
        from trellis2.modules import image_feature_extractor

        cutouts = [i for i in ctx.inputs if i.role == "cutout"]
        used = cutouts[:4] if settings["several_pictures"] else (cutouts or ctx.inputs)[:1]
        pictures = []
        for item in used:
            image = Image.open(item.path)
            if image.mode != "RGBA":
                raise ValueError("the cut-out has no transparency: the dashboard must send RGBA")
            pictures.append(prepare(image))

        ready = Prepared(key=(ctx.job_id, seed), cond={}, pictures=len(pictures),
                         way=settings["several_pictures"] if len(pictures) > 1 else None)
        with self.stages("reading the picture", 2.0):
            look = getattr(image_feature_extractor, self.cond_args["name"])(**self.cond_args["args"])
            look.cuda()
            self.pipe.image_cond_model, self.pipe.low_vram = look, False  # used twice, then gone
            try:
                for resolution in (512,) if settings["pipeline_type"] == "512" else (512, 1024):
                    each = [self.pipe.get_cond([p], resolution)["cond"] for p in pictures]
                    main = each[0]
                    ready.views[resolution] = each
                    ready.cond[resolution] = {"cond": main, "neg_cond": torch.zeros_like(main)}
                    if ready.way == "join":  # for comparison only: the features of all pictures, one after the other
                        cond = torch.cat(each, dim=1)
                        ready.cond[resolution] = {"cond": cond, "neg_cond": torch.zeros_like(cond)}
            finally:
                self.pipe.image_cond_model, self.pipe.low_vram = None, True
                del look
                free_gpu_memory()

        size = ctx.target_dimensions_m or {}
        listed = tuple(size.get(axis) or 0.0 for axis in ("width", "depth", "height"))
        count = settings["rough_shapes"] if min(listed) > 0 else min(settings["rough_shapes"], 4)
        params = self._sampler(settings, "ss", "sparse_structure")
        first = [self.pipe.models[n] for n in ("sparse_structure_flow_model", "sparse_structure_decoder")]
        with self.stages(f"{count} rough shapes"):
            for network in first:
                network.hold(True)
            try:
                for number in range(count):
                    ctx.step(5 + 25 * number / count, f"rough shape {number + 1} of {count}")

                    def rough(cond: dict[int, Any], number: int = number) -> Any:
                        torch.manual_seed(seed + number)
                        return self.pipe.sample_sparse_structure(cond[512], FINE_GRID, 1, params)

                    coords = self._look(ready, "sparse_structure", [first[0]], rough, first_stage=True)
                    ready.rough.append(_measure(coords, listed, seed + number))
            finally:
                for network in first:
                    network.hold(False)
                    network.dress(None)
        ready.rough = [r for r in ready.rough if r["coords"] is not None]
        if not ready.rough:
            raise RuntimeError("every rough shape came out empty: the cut-out may show nothing the model knows")
        if min(listed) > 0:
            ready.rough.sort(key=lambda r: r["stretch"])  # stable: equal ones keep the order of their seeds
        ready.stages = self.stages.done
        return ready

    def _look(self, ready: Prepared, sampler_name: str, networks: list[OnDemand], stage: Callable[[dict[int, Any]], Any],
              first_stage: bool = False) -> Any:
        """Run one stage with the pictures used the chosen way. When the card's memory runs out for `route`, the stage runs
        again with `cycle`, and so do the ones after it: `stage` sets its own seed, so nothing else changes."""
        import torch

        if ready.way in (None, "join"):
            return stage(ready.cond)
        sampler = getattr(self.pipe, f"{sampler_name}_sampler")
        if ready.way == "route":
            router = ready.router if first_stage and ready.router else several.Router(ready.pictures)
            joint = {r: torch.cat(each, dim=1) for r, each in ready.views.items()}
            if router is not ready.router:
                for network in networks:
                    network.drop()  # one that is held was read without the router
                    network.dress(router.into)
            ready.router = router if first_stage else None
            try:
                if first_stage:
                    router.tokens = ready.views[512][0].shape[1]
                    with several.main_first(sampler, ready.cond[512]["cond"], joint[512]):
                        return stage(ready.cond)
                router.tokens = None  # each resolution has its own number of tokens
                every = {id(joint[r]): each[0].shape[1] for r, each in ready.views.items()}
                with several.told_apart(sampler, router, every):
                    return stage({r: {"cond": joint[r], "neg_cond": ready.cond[r]["neg_cond"]} for r in joint})
            except RuntimeError as exc:
                if not several.out_of_memory(exc):
                    raise
                ready.way, ready.fell_back = "cycle", f"{sampler_name}: {str(exc)[:200]}"
                self.say("the graphics memory is too small to give every part its best picture: the pictures are used in turn")
            finally:
                if not first_stage:
                    for network in networks:
                        network.dress(None)
                        network.drop()
                del joint
            free_gpu_memory()
        with several.in_turn(sampler, ready.views):
            return stage(ready.cond)

    def generate(self, ctx: JobContext) -> EngineResult:
        import torch

        self.stages, self.say = Stages(), lambda message: ctx.report(None, message)
        settings = self.settings(ctx)
        seed = int(ctx.param("seed", 1)) - ctx.candidate  # the worker adds the candidate's number
        ctx.step(3, "reading the picture and trying rough shapes")
        with torch.no_grad():
            if self.prepared is None or self.prepared.key != (ctx.job_id, seed):
                self.prepared = None
                self.prepared = self._prepare(ctx, settings, seed)
                self.stages = Stages()
            ready = self.prepared
            self._sampler(settings, "ss", "sparse_structure")
            chosen = ready.rough[ctx.candidate % len(ready.rough)]
            ctx.step(30, f"finishing seed {chosen['seed']} (stretch ×{chosen['stretch']:.2f})" if chosen["stretch"]
                     else f"finishing seed {chosen['seed']}")
            mesh, resolution = self._finish(ctx, settings, ready, chosen)
        return self._export(ctx, settings, ready, chosen, mesh, resolution)

    def _finish(self, ctx: JobContext, settings: dict[str, Any], ready: Prepared, chosen: dict[str, Any]) -> tuple[Any, int]:
        import torch

        pipe, (shape_names, tex_name, grid, resolution) = self.pipe, MODES[settings["pipeline_type"]]
        coords = chosen["coords"]
        if grid != FINE_GRID:  # what TRELLIS.2's max pooling gives: a coarse cell is full when any of its fine ones is
            coords = torch.cat([coords[:, :1], coords[:, 1:] // (FINE_GRID // grid)], dim=1).unique(dim=0)
        fine = 512 if settings["pipeline_type"] == "512" else 1024
        shape, texture = self._sampler(settings, "shape", "shape_slat"), self._sampler(settings, "tex", "tex_slat")
        networks = [pipe.models[name] for name in shape_names]
        torch.manual_seed(chosen["seed"])

        def shaping(cond: dict[int, Any]) -> tuple[Any, int]:
            if ready.way:  # it may run a second time (`_look`): the same noise then
                torch.manual_seed(chosen["seed"])
            if len(networks) == 2:
                return pipe.sample_shape_slat_cascade(cond[512], cond[1024], *networks, 512, resolution, coords, shape,
                                                      int(settings["max_num_tokens"]))
            return pipe.sample_shape_slat(cond[fine], networks[0], coords, shape), resolution

        def painting(cond: dict[int, Any]) -> Any:
            if ready.way:
                torch.manual_seed(chosen["seed"] + 1)
            return pipe.sample_tex_slat(cond[fine], pipe.models[tex_name], latent, texture)

        try:
            with self.stages("shape"):
                latent, resolution = self._look(ready, "shape_slat", networks, shaping)
            ctx.step(55, "texture")
            with self.stages("texture"):
                paint = self._look(ready, "tex_slat", [pipe.models[tex_name]], painting)
            free_gpu_memory()
            ctx.step(75, "decoding")
            with self.stages("decoding"):
                mesh = pipe.decode_latent(latent, paint, resolution)[0]
        finally:
            for network in pipe.models.values():  # nothing may stay on the card for the next step
                network.drop()
        return mesh, int(resolution)

    def _export(self, ctx: JobContext, settings: dict[str, Any], ready: Prepared, chosen: dict[str, Any], mesh: Any,
                resolution: int) -> EngineResult:
        import o_voxel

        free_gpu_memory()
        ctx.step(80, "remeshing, baking PBR textures")
        with self.stages("making the GLB", 2.0):
            mesh.simplify(16777216)  # nvdiffrast's limit, as in the official example
            glb = o_voxel.postprocess.to_glb(
                vertices=mesh.vertices, faces=mesh.faces, attr_volume=mesh.attrs, coords=mesh.coords,
                attr_layout=mesh.layout, voxel_size=mesh.voxel_size, aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
                decimation_target=int(settings["decimation_target"]), texture_size=int(settings["texture_size"]),
                remesh=True, remesh_band=1, remesh_project=0, verbose=False,
            )
            out = ctx.work_dir / "trellis2.glb"
            glb.export(str(out), extension_webp=False)  # PNG: nothing is lost before the dashboard makes the light file
        del mesh, glb
        free_gpu_memory()
        ctx.step(95, "done")
        rough = [{k: v for k, v in r.items() if k != "coords"} for r in ready.rough]
        meta = {
            "engine_version": "TRELLIS.2-4B", "checked_against": CHECKED_AGAINST, "seed": chosen["seed"],
            "settings": settings, "resolution": resolution, "pictures": ready.pictures, "rough_shapes": rough,
            "several_pictures": {"asked": settings["several_pictures"] if ready.pictures > 1 else None, "used": ready.way,
                                 "why": ready.fell_back},
            "stages": [*ready.stages, *self.stages.done],
        }
        ready.stages = []  # told once, with the first candidate
        return EngineResult(out, meta, scores={"rough_stretch": chosen["stretch"]} if chosen["stretch"] else {})


def _measure(coords: Any, listed: tuple[float, ...], seed: int) -> dict[str, Any]:
    """A rough shape's extent on the fine grid (x is the width, y the depth, z the height) against the listed size."""
    if len(coords) == 0:
        return {"seed": seed, "stretch": None, "turned": False, "coords": None}
    low, high = coords[:, 1:].min(0), coords[:, 1:].max(0)
    low, high = getattr(low, "values", low), getattr(high, "values", high)  # torch gives (values, indices)
    extent = tuple(float(h) - float(l) + 1 for l, h in zip(low.tolist(), high.tolist()))
    stretch, turned = proportions(extent, listed) if min(listed) > 0 else (None, False)
    return {"seed": seed, "stretch": None if stretch is None else round(stretch, 3), "turned": turned,
            "extent": [int(e) for e in extent], "coords": coords}


def _cuda_device() -> Any:
    import torch

    if not torch.cuda.is_available():
        raise EngineUnavailable("no CUDA GPU visible to PyTorch")
    return torch.device("cuda")
