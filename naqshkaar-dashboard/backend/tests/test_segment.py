"""Click the object: what is asked of the model and what is made of its answer. The model itself is played by the test."""

import hashlib
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from PIL import Image

from naqshkaar_dashboard import segment


class Played:
    """Stands where onnxruntime's session stands: the encoder gives three pieces, the decoder three outlines."""

    def __init__(self, name, asked, masks, scores):
        self.name, self.asked, self.masks, self.scores = name, asked, masks, scores

    def get_inputs(self):
        if self.name.startswith("vision"):
            return [SimpleNamespace(name="pixel_values")]
        return [SimpleNamespace(name=n) for n in ("input_points", "input_labels", "input_boxes", *(f"image_embeddings.{i}" for i in range(3)))]

    def get_outputs(self):
        return [SimpleNamespace(name=n) for n in ("iou_scores", "pred_masks", "object_score_logits")]

    def run(self, _, given):
        self.asked.append((self.name, given))
        if self.name.startswith("vision"):
            return [np.zeros((1, 1, 1), np.float32)] * 3
        return [np.array([[self.scores]], np.float32), np.array([[self.masks]], np.float32), np.zeros((1, 1))]


def block(left, top, right, bottom, size=64):
    """Scores of an outline: sure inside, sure of the opposite outside."""
    out = np.full((size, size), -5.0, np.float32)
    out[top:bottom, left:right] = 5.0
    return out


KNOB, DRAWER, TABLE = block(30, 30, 34, 34), block(20, 24, 44, 40), block(10, 10, 54, 60)


@pytest.fixture
def model(monkeypatch):
    asked = []
    answer = SimpleNamespace(asked=asked, masks=[KNOB, DRAWER, TABLE], scores=[0.9, 0.8, 0.7])
    monkeypatch.setattr(segment, "installed", lambda: True)
    monkeypatch.setattr(segment, "_session", lambda name: Played(name, asked, answer.masks, answer.scores))
    monkeypatch.setattr(segment, "_decoder", None)
    segment._seen.clear()
    yield answer
    segment._seen.clear()


def area(mask):
    return float((np.asarray(mask) > 127).mean())


def test_one_click_takes_the_whole_thing_not_its_knob(model):
    mask = segment.outline("a", Image.new("RGB", (640, 320), "white"), [(0.5, 0.5, True)], None)
    assert mask.mode == "L" and mask.size == (640, 320)
    assert area(mask) == pytest.approx((44 * 50) / 64**2, abs=0.02)


def test_an_answer_the_model_is_unsure_of_is_not_taken_for_being_large(model):
    model.scores = [0.9, 0.8, 0.6]  # the largest is 0.3 less sure than the best
    mask = segment.outline("a", Image.new("RGB", (64, 64)), [(0.5, 0.5, True)], None)
    assert area(mask) == pytest.approx((24 * 16) / 64**2, abs=0.03)


@pytest.mark.parametrize(("points", "box"), [([(0.5, 0.5, True), (0.1, 0.1, False)], None), ([], (0.4, 0.4, 0.6, 0.6)), ([(0.5, 0.5, True)], (0.4, 0.4, 0.6, 0.6))])  # fmt: skip
def test_who_says_more_gets_exactly_the_best_answer(model, points, box):
    mask = segment.outline("a", Image.new("RGB", (64, 64)), points, box)
    assert area(mask) == pytest.approx(16 / 64**2, abs=0.01)


def test_clicks_and_a_frame_are_given_in_the_models_own_measure(model):
    segment.outline("a", Image.new("RGB", (640, 320)), [(0.25, 0.5, True), (1.0, 0.0, False)], (0.0, 0.5, 1.0, 1.0))
    _, given = model.asked[-1]
    assert given["input_points"].tolist() == [[[[256.0, 512.0], [1024.0, 0.0]]]]
    assert given["input_labels"].tolist() == [[[1, 0]]]
    assert given["input_boxes"].tolist() == [[[0.0, 512.0, 1024.0, 1024.0]]]


def test_a_picture_is_looked_at_once_and_only_two_are_kept(model):
    img = Image.new("RGB", (32, 32))
    for key in ("a", "a", "b", "a", "c", "a", "b"):
        segment.outline(key, img, [(0.5, 0.5, True)], None)
    looked = [name for name, _ in model.asked if name.startswith("vision")]
    assert len(looked) == 4  # a, b, c, and b again: it had to go for c
    assert list(segment._seen) == ["a", "b"]


def test_nothing_pointed_at_is_a_plain_question(model):
    with pytest.raises(ValueError, match="Click on the product first"):
        segment.outline("a", Image.new("RGB", (8, 8)), [], None)
    assert model.asked == []


def test_without_the_model_it_says_how_to_get_it(monkeypatch):
    monkeypatch.setattr(segment, "installed", lambda: False)
    with pytest.raises(segment.NotInstalled, match="get-click-model"):
        segment.outline("a", Image.new("RGB", (8, 8)), [(0.5, 0.5, True)], None)


# -------------------------------------------------------------------------------- fetching it


@pytest.fixture
def shelf(monkeypatch, tmp_path):
    files = {"one.onnx": b"the encoder", "two.onnx": b"the decoder"}
    monkeypatch.setattr(segment, "FILES", {n: hashlib.sha256(b).hexdigest() for n, b in files.items()})
    monkeypatch.setattr(segment, "folder", lambda: tmp_path / "sam")
    asked = []

    def serve(request):
        name = request.url.path.rsplit("/", 1)[1]
        asked.append(str(request.url))
        return httpx.Response(200, content=files[name]) if name in files else httpx.Response(404)

    return SimpleNamespace(files=files, asked=asked, client=httpx.Client(transport=httpx.MockTransport(serve)), folder=tmp_path / "sam")


def test_fetching_keeps_only_what_has_the_right_checksum(shelf):
    segment.download(shelf.client)
    assert segment.installed() and {p.name for p in shelf.folder.iterdir()} == {"one.onnx", "two.onnx"}
    assert all(url.startswith(segment.SOURCE) and segment.VERSION in url for url in shelf.asked)
    segment.download(shelf.client)
    assert len(shelf.asked) == 2  # what is there and right is not fetched again


def test_a_file_that_was_changed_on_the_way_is_never_kept(shelf):
    shelf.files["two.onnx"] = b"something else"
    with pytest.raises(RuntimeError, match="wrong checksum"):
        segment.download(shelf.client)
    assert not segment.installed() and {p.name for p in shelf.folder.iterdir()} == {"one.onnx"}


def test_a_damaged_file_on_the_disk_is_fetched_again(shelf):
    segment.download(shelf.client)
    (shelf.folder / "one.onnx").write_bytes(b"cut off")
    segment.download(shelf.client)
    assert (shelf.folder / "one.onnx").read_bytes() == b"the encoder" and len(shelf.asked) == 3
