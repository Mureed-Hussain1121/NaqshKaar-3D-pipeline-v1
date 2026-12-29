"""Several photos for TRELLIS.2, on the processor with small stand-in networks built like its own (same names, same calls).

    cd naqshkaar-catalogue-studio/generator && python -m pytest tests        (needs torch and scipy, no graphics card)

What is proven here is the mechanics. Whether the models get better is not: that takes the GPU computer.
"""
import pytest

torch = pytest.importorskip("torch")
nn, F = torch.nn, torch.nn.functional

from naqshkaar_generator.engines import several  # noqa: E402

HEADS, WIDTH = 2, 16


class Sparse:
    def __init__(self, feats, coords):
        self.feats, self.coords = feats, coords

    def replace(self, feats):
        return Sparse(feats, self.coords)


class Norm(nn.Module):
    def __init__(self, dim, heads):
        super().__init__()
        self.scale, self.gamma = dim ** 0.5, nn.Parameter(torch.ones(heads, dim))

    def forward(self, x):
        return F.normalize(x, dim=-1) * self.gamma * self.scale


class Cross(nn.Module):
    """TRELLIS.2's cross-attention, sparse or dense, with PyTorch's own attention."""

    def __init__(self, norm=True):
        super().__init__()
        self._type, self.num_heads, self.qk_rms_norm = "cross", HEADS, norm
        self.to_q, self.to_kv, self.to_out = nn.Linear(WIDTH, WIDTH), nn.Linear(WIDTH, 2 * WIDTH), nn.Linear(WIDTH, WIDTH)
        self.q_rms_norm, self.k_rms_norm = Norm(WIDTH // HEADS, HEADS), Norm(WIDTH // HEADS, HEADS)

    def forward(self, x, context=None):
        feats = x.feats if isinstance(x, Sparse) else x[0]
        q = self.to_q(feats).reshape(len(feats), HEADS, -1)
        k, v = self.to_kv(context[0]).reshape(context.shape[1], 2, HEADS, -1).unbind(1)
        if self.qk_rms_norm:
            q, k = self.q_rms_norm(q), self.k_rms_norm(k)
        out = F.scaled_dot_product_attention(q.transpose(0, 1), k.transpose(0, 1), v.transpose(0, 1)).transpose(0, 1)
        out = self.to_out(out.reshape(len(feats), -1))
        return x.replace(out) if isinstance(x, Sparse) else out[None]


class Net(nn.Module):
    def __init__(self):
        super().__init__()
        self.one, self.two, self.mix = Cross(), Cross(norm=False), nn.Linear(WIDTH, WIDTH)

    def forward(self, x, t, cond):
        for layer in (self.one, self.two):
            h = layer(x, cond)
            x = x.replace(x.feats + h.feats) if isinstance(x, Sparse) else x + h
        return x.replace(self.mix(x.feats) * t) if isinstance(x, Sparse) else self.mix(x) * t


class Euler:
    """The sampler's shape: sample -> sample_once -> the model with and without the picture."""

    def __init__(self):
        self.seen = []

    def sample_once(self, model, x, t, t_prev, cond=None, neg_cond=None, guidance=3.0):
        self.seen.append(cond)
        good, none = model(x, t, cond), model(x, t, neg_cond)
        if isinstance(x, Sparse):
            return x.replace(x.feats - (t - t_prev) * (guidance * good.feats + (1 - guidance) * none.feats))
        return x - (t - t_prev) * (guidance * good + (1 - guidance) * none)

    def sample(self, model, noise, cond=None, steps=4, **kwargs):
        x = noise
        for n in range(steps):
            x = self.sample_once(model, x, 1 - n / steps, 1 - (n + 1) / steps, cond, **kwargs)
        return x


def features(seed, patches=20):
    torch.manual_seed(seed)
    return torch.randn(1, several.GLOBAL_TOKENS + patches, WIDTH)


def voxels(n=60, seed=5):
    torch.manual_seed(seed)
    coords = torch.cat([torch.zeros(n, 1, dtype=torch.int32), torch.randint(0, 9, (n, 3), dtype=torch.int32)], dim=1)
    return Sparse(torch.randn(n, WIDTH), coords)


@pytest.fixture
def net():
    torch.manual_seed(1)
    with torch.no_grad():
        yield Net().eval()


def route(net, sampler, pictures, noise, steps=4):
    router = several.Router(len(pictures))
    router.into(net)
    joint = torch.cat(pictures, dim=1)
    with several.told_apart(sampler, router, {id(joint): pictures[0].shape[1]}):
        return sampler.sample(net, noise, cond=joint, steps=steps, neg_cond=torch.zeros_like(pictures[0])), router


def once(net, picture, noise, steps=4):
    return Euler().sample(net, noise, cond=picture, steps=steps, neg_cond=torch.zeros_like(picture))


def test_cycle_goes_through_the_pictures_and_starts_again_with_every_run(net):
    a, b, c = features(1), features(2), features(3)
    sampler = Euler()
    with several.in_turn(sampler, {512: [a, b, c]}):
        for _ in range(2):
            sampler.sample(net, voxels(), cond=a, steps=4, neg_cond=torch.zeros_like(a))
    assert [next(i for i, p in enumerate((a, b, c)) if p is s) for s in sampler.seen] == [0, 1, 2, 0] * 2
    sampler.sample(net, voxels(), cond=a, steps=2, neg_cond=torch.zeros_like(a))  # and leaves the sampler as it was
    assert all(s is a for s in sampler.seen[-2:])


@pytest.mark.parametrize("dense", [False, True])
def test_the_same_picture_twice_gives_the_same_as_once(net, dense):
    picture = features(1)
    noise = torch.randn(1, 64, WIDTH) if dense else voxels()
    value = lambda x: x if dense else x.feats  # noqa: E731
    alone = value(once(net, picture, noise))
    sampler = Euler()
    with several.in_turn(sampler, {512: [picture, picture.clone()]}):
        cycled = sampler.sample(net, noise, cond=picture, steps=4, neg_cond=torch.zeros_like(picture))
    assert torch.equal(value(cycled), alone)
    routed, router = route(net, Euler(), [picture, picture.clone()], noise)
    assert torch.allclose(value(routed), alone, atol=1e-4) and router.shares == [1.0, 0.0]


def look_layer():
    """A cross-attention that can be read by eye: the first half of a feature is what is looked for (or offered), the
    second half what is given."""
    layer = Cross(norm=False)
    half = WIDTH // HEADS
    with torch.no_grad():
        for m in (layer.to_q, layer.to_kv, layer.to_out):
            m.weight.zero_()
            m.bias.zero_()
        layer.to_q.weight.copy_(torch.eye(WIDTH))
        layer.to_kv.weight[:WIDTH].copy_(torch.eye(WIDTH))
        layer.to_kv.weight[WIDTH:].copy_(torch.eye(WIDTH))
        layer.to_out.weight.copy_(torch.eye(WIDTH))
    assert half * HEADS == WIDTH
    return layer


def one_hot(place, size=12.0):
    out = torch.zeros(WIDTH)
    out[place] = out[place + WIDTH // HEADS] = size  # the same in both heads
    return out


def made_up():
    """Voxels on the left look for thing 1, on the right for thing 2. Picture A shows thing 1 on its patches, picture B
    thing 2. In both, the global tokens answer to everything a little: that is where a voxel looks that finds nothing."""
    where = torch.tensor([[0, x, y, z] for x in range(8) for y in range(3) for z in range(3)], dtype=torch.int32)
    left = where[:, 1] < 4
    feats = torch.where(left[:, None], one_hot(1), one_hot(2))
    everything = one_hot(1, 4.0) + one_hot(2, 4.0)
    picture = lambda shows: torch.stack([everything] * several.GLOBAL_TOKENS + [one_hot(shows)] * 3 + [one_hot(5, 1.0)] * 9)[None]  # noqa: E731
    return Sparse(feats, where), left, picture(1), picture(2)


def test_route_sends_each_voxel_to_the_picture_that_shows_it():
    layer, (x, left, a, b) = look_layer(), made_up()
    router = several.Router(2)
    router.tokens = a.shape[1]
    with torch.no_grad():
        out = router.attend(layer, layer.forward, x, torch.cat([a, b], dim=1)).feats
        from_a, from_b = layer(x, a).feats, layer(x, b).feats
    assert torch.allclose(out[left], from_a[left], atol=1e-4) and torch.allclose(out[~left], from_b[~left], atol=1e-4)
    assert router.shares == [0.5, 0.5]
    assert not torch.allclose(from_a[~left], from_b[~left], atol=1e-2)  # it would have been another answer


def test_one_voxel_that_disagrees_with_all_its_neighbours_follows_them():
    layer, (x, left, a, b) = look_layer(), made_up()
    odd = int(((x.coords[:, 1] == 1) & (x.coords[:, 2] == 1) & (x.coords[:, 3] == 1)).nonzero()[0, 0])
    x.feats[odd] = one_hot(2)
    router = several.Router(2)
    router.tokens = a.shape[1]
    with torch.no_grad():
        out = router.attend(layer, layer.forward, x, torch.cat([a, b], dim=1)).feats
        assert torch.allclose(out[odd], layer(x, a).feats[odd], atol=1e-4)
    assert router.shares == [0.5, 0.5]


def test_the_map_is_worked_through_in_pieces_with_the_same_answer(net, monkeypatch):
    pictures, noise = [features(1), features(2), features(3)], voxels()
    whole, _ = route(net, Euler(), pictures, noise)
    torch.manual_seed(1)
    fresh = Net().eval()
    monkeypatch.setattr(several, "MOST_CELLS", 1)  # one voxel at a time
    pieces, router = route(fresh, Euler(), pictures, noise)
    assert torch.allclose(whole.feats, pieces.feats, atol=1e-5) and abs(sum(router.shares) - 1) < 0.01


def test_the_pass_without_a_picture_is_not_touched(net):
    noise, nothing = voxels(), torch.zeros_like(features(1))
    before = net.one(noise, nothing).feats
    router = several.Router(2)
    router.into(net)
    router.tokens = nothing.shape[1]
    assert torch.equal(net.one(noise, nothing).feats, before)
    assert torch.equal(net.one(noise, features(4)).feats, Cross.forward(net.one, noise, features(4)).feats)  # nor one picture


def test_the_first_stage_sees_the_main_picture_alone_for_three_quarters(net):
    a, b = features(1), features(2)
    joint, sampler = torch.cat([a, b], dim=1), Euler()
    router = several.Router(2)
    router.into(net)
    router.tokens = a.shape[1]
    noise = torch.randn(1, 27, WIDTH)  # a cube of 3 by 3 by 3
    with several.main_first(sampler, a, joint):
        mixed = sampler.sample(net, noise, cond=a, steps=8, neg_cond=torch.zeros_like(a))
    assert [s is a for s in sampler.seen] == [True] * 6 + [False] * 2
    assert not torch.allclose(mixed, once(net, a, noise, steps=8), atol=1e-3)  # the second picture did change something
    with pytest.raises(ValueError, match="not a cube"):
        router.attend(net.one, net.one.forward, torch.randn(1, 26, WIDTH), joint)


def test_out_of_memory_is_recognised_and_nothing_else():
    assert several.out_of_memory(RuntimeError("CUDA out of memory. Tried to allocate 1 GiB"))
    assert not several.out_of_memory(RuntimeError("shapes do not match"))
