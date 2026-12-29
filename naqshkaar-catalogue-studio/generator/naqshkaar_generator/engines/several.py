"""Several photos of one product for TRELLIS.2, which was trained on one.

    join   the features of all pictures in one long row. For comparison only: shapes came out too fat or too thin.
    cycle  every sampling step looks at one picture, the next step at the next one. Simple, and it gave correct shapes
           (https://github.com/microsoft/TRELLIS.2/issues/103).
    route  every part of the object listens to the picture that shows it best. After UMI3D (https://arxiv.org/abs/2607.24298),
           written from the paper's description; it needs no training and uses TRELLIS.2's own weights.

How `route` finds the best picture for a voxel: in a cross-attention the voxel's query is matched with each picture alone.
The picture's tokens are 5 global ones (class and registers) and the patches. A voxel that finds itself in the picture
looks at patches; one that does not looks at the global tokens. So the picture with the most attention on its patches
wins; the choice is smoothed over the 10 nearest voxels, and the attention runs again with that picture's tokens only.
The pass without a picture (classifier-free guidance) stays exactly as it is.

One picture never comes here. Quality, speed and memory on a real card are NOT PROVEN: `naqshkaar-dashboard gpu-test several`.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import numpy as np

WAYS = (None, "join", "cycle", "route")
GLOBAL_TOKENS = 5  # DINOv3: one class token and four registers, then the patches
NEIGHBOURS = 10
MAIN_ALONE = 0.75  # this share of the first stage's steps sees only the main picture: it fixes the overall shape
MOST_CELLS = 24_000_000  # of an attention map at a time, about 100 MB; the whole map is never held


@contextmanager
def in_turn(sampler: Any, views: dict[int, list[Any]]) -> Iterator[None]:
    """`cycle`: step i of every sampling run sees picture i mod n. `views`: resolution -> each picture's features; the
    sampler is started with the main picture's and gets the others here."""
    by_main = {id(each[0]): each for each in views.values()}

    def choose(cond: Any, step: int, _share: float) -> Any:
        each = by_main.get(id(cond))
        return cond if each is None else each[step % len(each)]

    with _steps(sampler, choose):
        yield


@contextmanager
def main_first(sampler: Any, main: Any, all_of_them: Any, share: float = MAIN_ALONE) -> Iterator[None]:
    """`route`, first stage: the main picture alone, then all of them (the networks route them, see `Router`)."""
    with _steps(sampler, lambda cond, _step, done: all_of_them if cond is main and done >= share else cond):
        yield


@contextmanager
def _steps(sampler: Any, choose: Any) -> Iterator[None]:
    """Give every step of the sampler the features `choose(cond, step, share of the steps done)` returns."""
    real, state = sampler.sample_once, {"step": -1, "steps": 0}
    whole = sampler.sample

    def sample(model: Any, noise: Any, *args: Any, **kwargs: Any) -> Any:
        state.update(step=-1, steps=int(kwargs.get("steps", 0)))
        return whole(model, noise, *args, **kwargs)

    def once(model: Any, x_t: Any, t: float, t_prev: float, cond: Any = None, **kwargs: Any) -> Any:
        state["step"] += 1
        steps = state["steps"] or 1
        return real(model, x_t, t, t_prev, choose(cond, state["step"], state["step"] / steps), **kwargs)

    sampler.sample_once, sampler.sample = once, sample
    try:
        yield
    finally:
        del sampler.sample_once, sampler.sample


@contextmanager
def told_apart(sampler: Any, router: Router, tokens: dict[int, int]) -> Iterator[None]:
    """`route`, the later stages: tell the router how many tokens one picture has in this run (512 and 1024 differ).
    `tokens`: id of the joined features -> tokens of one picture."""
    def note(cond: Any, _step: int, _share: float) -> Any:
        router.tokens = tokens.get(id(cond))
        return cond

    with _steps(sampler, note):
        yield


class Router:
    """`route`: takes the place of every cross-attention of a network while several pictures are looked at."""

    def __init__(self, pictures: int) -> None:
        self.pictures = pictures
        self.near: tuple[tuple[int, int], Any] | None = None  # the last voxels, and the 10 nearest of each
        self.shares: list[float] = []  # how the last layer divided the voxels between the pictures

    def into(self, network: Any) -> None:
        """Every cross-attention of this network, sparse or dense, asks here from now on."""
        for module in network.modules():
            if getattr(module, "_type", None) == "cross":
                real = module.forward
                module.forward = lambda x, context=None, *a, _m=module, _r=real, **k: self.attend(_m, _r, x, context, *a, **k)

    def attend(self, layer: Any, real: Any, x: Any, context: Any, *args: Any, **kwargs: Any) -> Any:
        import torch

        tokens = getattr(context, "shape", (0, 0))[1]
        each = self.tokens
        if not isinstance(context, torch.Tensor) or each is None or tokens != each * self.pictures:
            return real(x, context, *args, **kwargs)  # one picture, or the pass without any
        sparse = hasattr(x, "feats")
        feats = x.feats if sparse else x.reshape(-1, x.shape[-1])
        q = layer.to_q(feats).reshape(len(feats), layer.num_heads, -1)
        if layer.qk_rms_norm:
            q = _norm(layer.q_rms_norm, q)
        views = [self._keys(layer, context[:, i * each:(i + 1) * each]) for i in range(self.pictures)]
        on_patches = torch.stack([self._on_patches(q, keys) for keys, _ in views])  # pictures x voxels
        choice = on_patches.argmax(dim=0)  # the main picture where they are equal
        choice = self._smooth(choice, x.coords[:, 1:] if sparse else _grid(x))
        self.shares = [round(float((choice == i).float().mean()), 3) for i in range(self.pictures)]
        out = torch.empty_like(q)
        for i, (keys, values) in enumerate(views):
            mine = (choice == i).nonzero()[:, 0]
            if len(mine):
                out[mine] = _attention(q[mine], keys, values)
        out = layer.to_out(out.reshape(len(feats), -1).to(feats.dtype))
        return x.replace(out) if sparse else out.reshape(*x.shape[:-1], -1)

    #: tokens of one picture; set before each stage, because it depends on the resolution
    tokens: int | None = None

    @staticmethod
    def _keys(layer: Any, one: Any) -> tuple[Any, Any]:
        kv = layer.to_kv(one).reshape(one.shape[1], 2, layer.num_heads, -1)
        keys, values = kv[:, 0], kv[:, 1]
        return (_norm(layer.k_rms_norm, keys) if layer.qk_rms_norm else keys), values

    @staticmethod
    def _on_patches(q: Any, keys: Any) -> Any:
        """How much of each voxel's attention goes to the patches of this picture, 0 to 1, over all heads."""
        import torch

        size = max(1, MOST_CELLS // (keys.shape[0] * keys.shape[1]))
        k = keys.permute(1, 2, 0).float()  # heads, channels, tokens
        out = []
        for part in q.split(size):
            weight = (part.permute(1, 0, 2).float() @ k / part.shape[-1] ** 0.5).softmax(dim=-1)
            out.append(weight[..., GLOBAL_TOKENS:].sum(dim=-1).mean(dim=0))
        return torch.cat(out)

    def _smooth(self, choice: Any, coords: Any) -> Any:
        """What most of the 10 nearest voxels chose; the voxel's own choice where that is a tie."""
        import torch

        count = len(coords)
        if count <= NEIGHBOURS:
            return choice
        places = coords.long() @ torch.tensor([1, 2053, 2053 ** 2], device=coords.device)
        key = (count, int((places % 1_000_003 * (places % 7919)).sum()))  # the same voxels for a whole run: looked up once
        if self.near is None or self.near[0] != key:
            from scipy.spatial import cKDTree

            where = coords.detach().cpu().numpy().astype(np.float32)
            _, found = cKDTree(where).query(where, k=NEIGHBOURS)
            self.near = key, torch.as_tensor(found, device=choice.device)
        votes = torch.nn.functional.one_hot(choice[self.near[1]], self.pictures).sum(dim=1).float()
        votes += 0.5 * torch.nn.functional.one_hot(choice, self.pictures)
        return votes.argmax(dim=1)


def _norm(layer: Any, x: Any) -> Any:
    """TRELLIS.2's RMS norm takes (tokens, heads, channels) as it is, dense or sparse."""
    return layer(x)


def _attention(q: Any, keys: Any, values: Any) -> Any:
    """Plain attention, by whatever PyTorch does best on this card: it holds no map either."""
    import torch

    out = torch.nn.functional.scaled_dot_product_attention(
        q.transpose(0, 1)[None], keys.transpose(0, 1)[None], values.transpose(0, 1)[None])
    return out[0].transpose(0, 1)


def _grid(x: Any) -> Any:
    """The places of a dense stage's tokens: a cube, in the order TRELLIS.2 flattens it."""
    import torch

    side = round(x.shape[1] ** (1 / 3))
    if side ** 3 != x.shape[1] or x.shape[0] != 1:
        raise ValueError(f"the first stage has {x.shape[1]} tokens: not a cube")
    axis = torch.arange(side, device=x.device)
    return torch.stack(torch.meshgrid(axis, axis, axis, indexing="ij"), dim=-1).reshape(-1, 3)


def out_of_memory(exc: BaseException) -> bool:
    return "out of memory" in str(exc).lower() or type(exc).__name__ == "OutOfMemoryError"
