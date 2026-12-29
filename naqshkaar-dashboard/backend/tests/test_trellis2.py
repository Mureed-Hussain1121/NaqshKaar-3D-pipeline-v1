"""The TRELLIS.2 adapter with a stand-in for the GPU: which network is on the card when, which shapes are finished, what
is recorded, and what the picture looks like. How fast, how good and how much memory it really takes is NOT PROVEN here:
that needs the GPU computer (docs/GPU_WORKER_SETUP.md).
"""

import contextlib
import json
import sys
import types

import numpy as np
import pytest
from PIL import Image

pytest.importorskip("naqshkaar_generator")
from naqshkaar_generator import memory, picture  # noqa: E402
from naqshkaar_generator.engines import base  # noqa: E402
from naqshkaar_generator.engines.trellis2 import MODES, Trellis2Engine, proportions  # noqa: E402

NAMES = ["sparse_structure_flow_model", "sparse_structure_decoder", "shape_slat_flow_model_512",
         "shape_slat_flow_model_1024", "shape_slat_decoder", "tex_slat_flow_model_512", "tex_slat_flow_model_1024",
         "tex_slat_decoder"]  # fmt: skip


class Tensor(np.ndarray):
    def unique(self, dim):
        return np.unique(np.asarray(self), axis=dim).view(Tensor)


def tensor(values):
    return np.asarray(values).view(Tensor)


class Machine:
    """What the stand-ins share: what is on the card now, everything that happened, how much memory is free."""

    def __init__(self):
        self.on_card, self.most, self.loaded, self.events, self.free_gb = set(), 0, [], [], 15.0
        self.seed, self.shapes = None, {}
        self.steps, self.stage, self.no_room_for = [], None, False

    def put(self, name):
        self.on_card.add(name)
        self.loaded.append(name)
        self.most = max(self.most, len(self.on_card))


@pytest.fixture
def gpu(monkeypatch, tmp_path):
    m = Machine()

    # --- torch, as far as the adapter itself uses it
    class Device:
        def __init__(self, name):
            self.name = name

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    torch = types.ModuleType("torch")
    torch.device, torch.no_grad = Device, contextlib.nullcontext
    torch.manual_seed = lambda seed: setattr(m, "seed", seed)
    torch.cat = lambda parts, dim=0: tensor(np.concatenate(parts, axis=dim))
    torch.zeros_like = lambda x: tensor(np.zeros_like(x))
    torch.cuda = types.SimpleNamespace(
        is_available=lambda: True, empty_cache=lambda: None, reset_peak_memory_stats=lambda: None,
        mem_get_info=lambda: (int(m.free_gb * memory.GB), 16 * memory.GB), max_memory_reserved=lambda: 5 * memory.GB,
        max_memory_allocated=lambda: 4 * memory.GB,
    )  # fmt: skip

    # --- a network: alive on the card from its making until nobody holds it any more
    class Network:
        def __init__(self, name, resolution, in_channels):
            self.name, self.resolution, self.in_channels = name, resolution, in_channels
            m.put(name)

        def __del__(self):
            m.on_card.discard(self.name)

        def __call__(self, *_, **__):
            return None

        def eval(self):
            return self

        def named_parameters(self):
            return [("weight", None)]

        def load_state_dict(self, state, strict):
            assert strict is False and state == {"device": "cuda"}
            return types.SimpleNamespace(missing_keys=m.events.count("missing weights") * ["weight"])

        def set_resolution(self, r):
            m.events.append(f"resolution {r}")

        def upsample(self, *_, **__):
            return None

        def modules(self):
            return []

    # --- a sampler: as many steps as asked for, each with the features it is given
    class Euler:
        def __init__(self, sigma_min):
            pass

        def sample_once(self, model, x, t, t_prev, cond=None, **kwargs):
            if m.no_room_for and cond.shape[1] > 5:
                raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 GiB")
            m.steps.append((m.stage, id(cond), cond.shape[1], kwargs["neg_cond"].shape[1]))

        def sample(self, model, noise, cond, neg_cond, steps, guidance_strength):
            for n in range(steps):
                self.sample_once(model, noise, 1 - n / steps, 1 - (n + 1) / steps, cond, neg_cond=neg_cond)

    models = types.ModuleType("trellis2.models")
    models.Net = Network
    safetensors = types.ModuleType("safetensors.torch")
    safetensors.load_file = lambda path, device: {"device": device}

    # --- TRELLIS.2's pipeline: the calls, their order and the way low_vram moves networks, as in its source
    class Pipeline:
        def __init__(self, models=None):
            assert models is None

        def get_cond(self, images, resolution):
            assert not self.low_vram and self.rembg_model is None
            return {"cond": self.image_cond_model(images, resolution)}

        def _run(self, network, *more, sampler=None, cond=None, params=None):
            network.to(self._device)
            network(*more)
            if sampler:
                m.stage = sampler
                getattr(self, f"{sampler}_sampler").sample(network, None, **cond, **params)
            network.cpu()

        def sample_sparse_structure(self, cond, resolution, num_samples, params):
            assert self.low_vram and num_samples == 1 and cond["neg_cond"].shape == cond["cond"].shape
            flow, decoder = self.models["sparse_structure_flow_model"], self.models["sparse_structure_decoder"]
            assert flow.resolution == 16  # read from its small file
            self._run(flow, sampler="sparse_structure", cond=cond, params=params)
            self._run(decoder)
            m.events.append(("rough", m.seed, resolution, params))
            w, d, h = m.shapes.get(m.seed, (40, 20, 20))
            grid = np.argwhere(np.ones((w, d, h), bool)) + 4
            return tensor(np.concatenate([np.zeros((len(grid), 1), int), grid], axis=1))

        def sample_shape_slat(self, cond, flow, coords, params):
            self._run(flow, sampler="shape_slat", cond=cond, params=params)
            m.events.append(("shape", m.seed, coords, params))
            return "latent"

        def sample_shape_slat_cascade(self, lr, cond, flow_lr, flow, lr_res, res, coords, params, max_num_tokens):
            assert flow_lr.in_channels == 32 and lr_res == 512
            self._run(flow_lr, sampler="shape_slat", cond=lr, params=params)
            decoder = self.models["shape_slat_decoder"].to(self._device)
            decoder.low_vram = True
            decoder.upsample("latent", upsample_times=4)
            self.models["shape_slat_decoder"].cpu()
            self.models["shape_slat_decoder"].low_vram = False
            self._run(flow, sampler="shape_slat", cond=cond, params=params)
            m.events.append(("shape", m.seed, coords, params))
            return "latent", res

        def sample_tex_slat(self, cond, flow, latent, params):
            assert flow[0].in_channels == 32  # not an nn.Module: asked as TRELLIS.2 asks a list
            self._run(flow, sampler="tex_slat", cond=cond, params=params)
            m.events.append(("texture", params))
            return "paint"

        def decode_latent(self, latent, paint, resolution):
            assert (latent, paint) == ("latent", "paint")
            self.models["shape_slat_decoder"].set_resolution(resolution)
            self._run(self.models["shape_slat_decoder"])
            self._run(self.models["tex_slat_decoder"])
            return [types.SimpleNamespace(simplify=lambda n: None, **dict.fromkeys(
                ("vertices", "faces", "attrs", "coords", "layout", "voxel_size")))]

    class Look:
        def __init__(self, model_name):
            m.put("DINOv3")

        def __del__(self):
            m.on_card.discard("DINOv3")

        def cuda(self):
            pass

        def __call__(self, images, resolution):
            m.events.append(("looked", resolution, images[0].size))
            m.pictures = getattr(m, "pictures", []) + [images[0]]
            return tensor(np.ones((1, 5, 8)))

    pipelines = types.ModuleType("trellis2.pipelines")
    pipelines.Trellis2ImageTo3DPipeline = Pipeline
    pipelines.samplers = types.SimpleNamespace(Euler=Euler)
    extractor = types.ModuleType("trellis2.modules.image_feature_extractor")
    extractor.Dino = Look
    modules = types.ModuleType("trellis2.modules")
    modules.image_feature_extractor = extractor
    package = types.ModuleType("trellis2")
    package.models = models

    def to_glb(**kwargs):
        m.events.append(("bake", kwargs["texture_size"], kwargs["decimation_target"], sorted(m.on_card)))
        return types.SimpleNamespace(export=lambda path, extension_webp: open(path, "wb").write(b"glb") if not extension_webp else 1 / 0)

    o_voxel = types.ModuleType("o_voxel")
    o_voxel.postprocess = types.SimpleNamespace(to_glb=to_glb)
    for name, module in {"torch": torch, "safetensors": types.ModuleType("safetensors"), "safetensors.torch": safetensors,
                         "trellis2": package, "trellis2.models": models, "trellis2.pipelines": pipelines,
                         "trellis2.modules": modules, "trellis2.modules.image_feature_extractor": extractor,
                         "o_voxel": o_voxel}.items():  # fmt: skip
        monkeypatch.setitem(sys.modules, name, module)

    # --- the model's folder
    folder = tmp_path / "model"
    (folder / "ckpts").mkdir(parents=True)
    for name in NAMES:
        (folder / "ckpts" / f"{name}.json").write_text(json.dumps(
            {"name": "Net", "args": {"name": name, "resolution": 16, "in_channels": 32}}))
        (folder / "ckpts" / f"{name}.safetensors").write_bytes(b"0" * 1000)
    sampler = lambda steps, guidance: {"name": "Euler", "args": {"sigma_min": 1e-5},  # noqa: E731
                                       "params": {"steps": steps, "guidance_strength": guidance}}
    (folder / "pipeline.json").write_text(json.dumps({"name": "x", "args": {
        "models": {n: f"ckpts/{n}" for n in NAMES}, "sparse_structure_sampler": sampler(12, 7.5),
        "shape_slat_sampler": sampler(12, 7.5), "tex_slat_sampler": sampler(12, 1.0), "shape_slat_normalization": {},
        "tex_slat_normalization": {}, "image_cond_model": {"name": "Dino", "args": {"model_name": "dino"}},
        "rembg_model": {"name": "Remover", "args": {}}}}))
    repo = tmp_path / "TRELLIS.2"
    repo.mkdir()
    monkeypatch.setenv("TRELLIS2_REPO", str(repo))
    monkeypatch.setenv("TRELLIS2_MODEL", str(folder))
    monkeypatch.setattr(memory, "free_ram_gb", lambda: 8.0)
    return m


def context(tmp_path, candidate=0, pictures=1, job="job", **params):
    inputs = []
    for n in range(pictures):
        path = tmp_path / f"in{n}.png"
        image = Image.new("RGBA", (300, 200), (0, 0, 0, 0))
        image.paste((200, 60 + n, 40, 255), (50, 60, 250, 140))
        image.save(path)
        inputs.append(base.InputImage(path, role="cutout"))
    work = tmp_path / f"work{candidate}"
    work.mkdir(exist_ok=True)
    # the worker adds the candidate's number to the seed
    return base.JobContext(job_id=job, params={"seed": 1 + candidate, **params}, inputs=inputs, work_dir=work,
                           candidate=candidate, target_dimensions_m={"width": 2.0, "depth": 1.0, "height": 1.0})  # fmt: skip


def run(tmp_path, engine=None, **kw):
    if engine is None:
        engine = Trellis2Engine()
        engine.load()
    return engine, engine.generate(context(tmp_path, **kw))


# ---------------------------------------------------------------- memory


def test_one_network_at_a_time_and_none_that_the_mode_does_not_use(gpu, tmp_path):
    engine = Trellis2Engine()
    engine.load()
    assert gpu.loaded == []  # loading the engine reads small files only
    run(tmp_path, engine)
    assert "tex_slat_flow_model_512" not in gpu.loaded  # 1024_cascade has no use for it
    assert gpu.most <= 2  # only the two small ones of the first stage stay side by side, twelve times over
    assert gpu.loaded.count("sparse_structure_flow_model") == 1
    assert not gpu.on_card
    assert gpu.events[-1] == ("bake", 4096, 500000, [])  # the card is empty before the GLB is made


@pytest.mark.parametrize("mode", list(MODES))
def test_each_mode_loads_what_it_needs_and_ends_with_an_empty_card(gpu, tmp_path, mode):
    _, result = run(tmp_path, pipeline_type=mode)
    shape, texture, grid, resolution = MODES[mode]
    used = {n for n in gpu.loaded if n.startswith(("shape_slat_flow", "tex_slat_flow"))}
    assert used == {*shape, texture} and not gpu.on_card
    assert result.meta["resolution"] == resolution and f"resolution {resolution}" in gpu.events
    coords = next(e[2] for e in gpu.events if e[0] == "shape")
    assert coords[:, 1:].max() < grid and len(np.unique(np.asarray(coords), axis=0)) == len(coords)
    assert [e[1] for e in gpu.events if e[0] == "looked"] == ([512] if mode == "512" else [512, 1024])


def test_too_little_memory_is_said_before_it_runs_out(gpu, tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "free_ram_gb", lambda: 1.2)
    with pytest.raises(memory.NotEnoughMemory, match=r"only 1.2 GB of main memory is free.*\.wslconfig"):
        run(tmp_path)
    monkeypatch.setattr(memory, "free_ram_gb", lambda: 8.0)
    gpu.free_gb = 0.8
    with pytest.raises(memory.NotEnoughMemory, match="graphics memory"):
        run(tmp_path)
    assert not gpu.on_card


def test_memory_that_nearly_ran_out_during_a_stage_stops_the_next_one(monkeypatch):
    free = iter([8.0, 8.0, *[0.3] * 50])
    monkeypatch.setattr(memory, "free_ram_gb", lambda: next(free))
    stages = memory.Stages(sample_seconds=60)
    with stages("texture"):
        pass
    assert stages.done[0]["least_free_ram_gb"] == 0.3
    with pytest.raises(memory.NotEnoughMemory, match="nearly ran out during 'texture'"), stages("decoding"):
        pass


def test_a_file_without_all_its_weights_is_refused(gpu, tmp_path):
    gpu.events.append("missing weights")
    with pytest.raises(ValueError, match="1 weights are not in the file"):
        run(tmp_path)


# ---------------------------------------------------------------- proportions


def test_stretch_is_measured_with_a_quarter_turn_allowed():
    assert proportions((40, 20, 20), (2, 1, 1)) == (1.0, False)
    assert proportions((20, 40, 20), (2, 1, 1)) == (1.0, True)
    assert proportions((40, 20, 10), (2, 1, 1)) == (2.0, False)
    assert proportions((0, 20, 10), (2, 1, 1))[0] == float("inf")


def test_twelve_rough_shapes_and_only_the_best_two_are_finished(gpu, tmp_path):
    gpu.shapes = {n: (40, 20, 10 + n) for n in range(1, 13)}  # seed 10 is exact, then 9 and 11
    gpu.shapes[3] = (20, 40, 20)  # exact too, lying the other way round; the earlier seed comes first
    engine, first = run(tmp_path, candidate=0)
    rough = [e[1] for e in gpu.events if e[0] == "rough"]
    assert rough == list(range(1, 13)) and first.meta["seed"] == 3
    _, second = run(tmp_path, engine, candidate=1)
    assert second.meta["seed"] == 10
    assert len([e for e in gpu.events if e[0] == "rough"]) == 12  # not made again for the second candidate
    best = first.meta["rough_shapes"][0]
    assert best == {"seed": 3, "stretch": 1.0, "turned": True, "extent": [20, 40, 20]}
    assert len(first.meta["rough_shapes"]) == 12 and first.scores == {"rough_stretch": 1.0}
    json.dumps(first.meta)  # it is sent as JSON

    # a worker that starts again with candidate 1 only makes the same choice
    _, again = run(tmp_path, candidate=1)
    assert again.meta["seed"] == 10
    # another job starts afresh
    run(tmp_path, engine, candidate=0, job="another")
    assert len([e for e in gpu.events if e[0] == "rough"]) == 36


# ---------------------------------------------------------------- settings


def test_every_setting_is_recorded_also_those_of_the_model_itself(gpu, tmp_path):
    _, result = run(tmp_path, tex_steps=25, shape_guidance=5, rough_shapes=3)
    s = result.meta["settings"]
    assert (s["pipeline_type"], s["texture_size"], s["rough_shapes"]) == ("1024_cascade", 4096, 3)
    assert (s["ss_steps"], s["ss_guidance"], s["shape_steps"], s["shape_guidance"]) == (12, 7.5, 12, 5.0)
    assert (s["tex_steps"], s["tex_guidance"]) == (25, 1.0)
    assert next(e[1] for e in gpu.events if e[0] == "texture") == {"steps": 25, "guidance_strength": 1.0}
    assert next(e[3] for e in gpu.events if e[0] == "shape") == {"steps": 12, "guidance_strength": 5.0}
    names = [x["stage"] for x in result.meta["stages"]]
    assert names == ["reading the picture", "3 rough shapes", "shape", "texture", "decoding", "making the GLB"]
    assert all({"seconds", "peak_ram_gb", "peak_vram_gb", "least_free_ram_gb"} <= x.keys() for x in result.meta["stages"])


def test_a_wrong_setting_is_refused_before_anything_is_loaded(gpu, tmp_path):
    for wrong in ({"pipeline_type": "2048"}, {"several_pictures": "guess"}):
        with pytest.raises(ValueError):
            run(tmp_path, **wrong)
    assert gpu.loaded == []


# ---------------------------------------------------------------- the picture


def test_the_product_fills_the_picture_at_full_resolution():
    big = Image.new("RGBA", (4000, 3000), (0, 0, 0, 0))
    stripes = np.zeros((1000, 3000, 4), np.uint8)
    stripes[:, :, 3], stripes[:, ::2, 0] = 255, 255
    big.paste(Image.fromarray(stripes), (500, 1000))
    ready = picture.prepare(big)
    assert ready.size == (1024, 1024) and ready.mode == "RGB"
    filled = np.argwhere(np.asarray(ready).max(axis=2) > 8)
    assert filled[:, 1].min() == 0 and filled[:, 1].max() == 1023  # no margin left
    assert abs(filled[:, 0].min() + filled[:, 0].max() - 1023) <= 2  # centred
    small = Image.new("RGBA", (100, 50), (9, 9, 9, 255))
    assert picture.prepare(small).size == (100, 100)  # never blown up
    with pytest.raises(ValueError, match="empty"):
        picture.prepare(Image.new("RGBA", (10, 10), (0, 0, 0, 0)))


def test_a_white_fringe_takes_the_products_colour_and_nothing_else_changes():
    data = np.zeros((60, 60, 4), np.uint8)
    data[10:50, 10:50] = (30, 40, 60, 255)
    data[9, 9:51] = data[50, 9:51] = (220, 222, 225, 90)  # dark sofa, white background, half transparent edge
    data[9:51, 9] = data[9:51, 50] = (220, 222, 225, 90)
    out = np.asarray(picture.clean_edges(Image.fromarray(data, "RGBA")))
    assert np.abs(out[9, 20, :3].astype(int) - (30, 40, 60)).max() <= 1
    assert (out[..., 3] == data[..., 3]).all() and (out[10:50, 10:50] == data[10:50, 10:50]).all()


# ---------------------------------------------------------------- several pictures


def test_several_pictures_are_off_unless_asked_for(gpu, tmp_path):
    _, one = run(tmp_path, pictures=3)
    assert one.meta["pictures"] == 1 and len(gpu.pictures) == 2  # 512 and 1024 of the first
    engine, three = run(tmp_path, pictures=3, several_pictures="join")
    assert three.meta["pictures"] == 3 and three.meta["settings"]["several_pictures"] == "join"
    assert engine.prepared.cond[1024]["cond"].shape == (1, 15, 8)  # their features one after the other
    assert engine.prepared.cond[1024]["neg_cond"].shape == (1, 15, 8)


def pictures_seen(gpu, stage):
    """Which picture each step of this stage looked at, by the order they first appear."""
    seen: list[int] = []
    out = []
    for at, cond, _tokens, _neg in gpu.steps:
        if at == stage:
            if cond not in seen:
                seen.append(cond)
            out.append(seen.index(cond))
    return out


@pytest.mark.parametrize("way", [None, "join", "cycle", "route"])
def test_one_picture_gives_exactly_todays_result_in_every_mode(gpu, tmp_path, way):
    _, result = run(tmp_path, several_pictures=way, rough_shapes=1)
    assert result.meta["pictures"] == 1 and result.meta["several_pictures"] == {"asked": None, "used": None, "why": None}
    for stage in ("sparse_structure", "tex_slat"):
        assert set(pictures_seen(gpu, stage)) == {0}
    assert {(tokens, neg) for _, _, tokens, neg in gpu.steps} == {(5, 5)}


def test_cycle_shows_one_picture_per_step_in_turn_in_all_three_stages(gpu, tmp_path):
    _, result = run(tmp_path, pictures=3, several_pictures="cycle", rough_shapes=2, ss_steps=4, shape_steps=4, tex_steps=4)
    assert result.meta["several_pictures"] == {"asked": "cycle", "used": "cycle", "why": None} and result.meta["pictures"] == 3
    assert pictures_seen(gpu, "sparse_structure") == [0, 1, 2, 0] * 2  # both rough shapes start with the main one
    assert pictures_seen(gpu, "tex_slat") == [0, 1, 2, 0]
    shape = pictures_seen(gpu, "shape_slat")  # 512 first, then the same three pictures at 1024
    assert shape == [0, 1, 2, 0, 3, 4, 5, 3]
    assert all(tokens == neg == 5 for _, _, tokens, neg in gpu.steps)  # never more than one picture at a time


def test_route_gives_the_main_picture_the_first_part_and_joins_them_after_it(gpu, tmp_path):
    _, result = run(tmp_path, pictures=2, several_pictures="route", rough_shapes=2, ss_steps=8, shape_steps=3, tex_steps=3)
    assert result.meta["several_pictures"]["used"] == "route"
    first = [tokens for stage, _, tokens, _ in gpu.steps if stage == "sparse_structure"]
    assert first == ([5] * 6 + [10] * 2) * 2  # 75 % of 8 steps see the main picture alone
    assert all(tokens == 10 for stage, _, tokens, _ in gpu.steps if stage != "sparse_structure")
    assert all(neg == 5 for *_, neg in gpu.steps)  # the pass without a picture stays as it is
    assert gpu.loaded.count("sparse_structure_flow_model") == 1 and not gpu.on_card


def test_when_the_card_is_too_small_for_route_the_job_goes_on_with_cycle_and_says_so(gpu, tmp_path):
    gpu.no_room_for = True
    said = []
    engine = Trellis2Engine()
    engine.load()
    ctx = context(tmp_path, pictures=2, several_pictures="route", rough_shapes=1, ss_steps=4, shape_steps=2, tex_steps=2)
    ctx.report = lambda progress, message: said.append(message)
    result = engine.generate(ctx)
    used = result.meta["several_pictures"]
    assert (used["asked"], used["used"]) == ("route", "cycle") and "out of memory" in used["why"]
    assert any("in turn" in m for m in said if m)
    assert pictures_seen(gpu, "tex_slat") == [0, 1]
    json.dumps(result.meta)
