"""Click the object: the outline of whatever a person points at in a picture.

Segment Anything 2.1, the tiny model (Meta, Apache 2.0, code and weights), as ONNX on the processor. Optional: 155 MB,
fetched once by `naqshkaar-dashboard get-click-model`, from one fixed version, and every file is checked. It chooses
pixels and nothing else: the colours always come from the store's picture (services/pictures.save_mask).
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from naqshkaar_dashboard.config import get_settings

VERSION = "b9034919d2d898944252ac8984061e0efa48ed21"
SOURCE = f"https://huggingface.co/onnx-community/sam2.1-hiera-tiny-ONNX/resolve/{VERSION}/onnx/"
FILES = {
    "vision_encoder.onnx": "4f30aacd3aaefbca81a0b7fe4c1fc96345570ea0a6f80ced599493d1b3be2e8c",
    "vision_encoder.onnx_data": "e83df9866a5afe68ea7f0f721f18f65137fc3acbf0da1c74e946d363e09c69cc",
    "prompt_encoder_mask_decoder.onnx": "874414704c5d686db7d206a35f6e15d26563d50c8c4468fccc6739bd7e491dcf",
    "prompt_encoder_mask_decoder.onnx_data": "e9874d900dd4134ed60eab1e97910327c2419e0b2954485d8fd6e7f1a1470f47",
}
NAME = "Segment Anything 2.1 tiny (Apache 2.0)"
MISSING = "“Click the object” needs a model that is not on this computer yet (155 MB, free). Run once: naqshkaar-dashboard get-click-model"
SIDE = 1024
MEAN, STD = np.array([0.485, 0.456, 0.406], np.float32), np.array([0.229, 0.224, 0.225], np.float32)

_lock = threading.Lock()  # one picture at a time
_seen: OrderedDict[str, list[np.ndarray]] = OrderedDict()  # the last pictures as the model sees them, 16 MB each
_decoder: Any = None


class NotInstalled(Exception):
    pass


def folder() -> Path:
    return get_settings().data_dir / "models" / "sam2.1-tiny"


def installed() -> bool:
    return all((folder() / name).is_file() for name in FILES)


def download(client: Any, say=lambda line: None) -> None:
    """Fetch what is missing. A file with another checksum is never kept."""
    folder().mkdir(parents=True, exist_ok=True)
    for name, wanted in FILES.items():
        target = folder() / name
        if target.is_file() and _sum(target) == wanted:
            continue
        say(f"Fetching {name}")
        partial, digest = target.with_suffix(target.suffix + ".part"), hashlib.sha256()
        with client.stream("GET", SOURCE + name, follow_redirects=True) as response:
            response.raise_for_status()
            with partial.open("wb") as fh:
                for chunk in response.iter_bytes(1 << 20):
                    digest.update(chunk)
                    fh.write(chunk)
        if digest.hexdigest() != wanted:
            partial.unlink()
            raise RuntimeError(f"{name} has the wrong checksum; it was not kept")
        partial.replace(target)


def _sum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _session(name: str) -> Any:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.enable_cpu_mem_arena = False  # give the memory back afterwards
    options.intra_op_num_threads = 4
    return ort.InferenceSession(str(folder() / name), options, providers=["CPUExecutionProvider"])


def _look(key: str, img: Image.Image) -> list[np.ndarray]:
    """The picture as the model sees it. Slow (seconds), so it is kept for the next click."""
    if key not in _seen:
        rgb = np.asarray(img.convert("RGB").resize((SIDE, SIDE), Image.Resampling.BILINEAR), np.float32) / 255
        x = ((rgb - MEAN) / STD).transpose(2, 0, 1)[None]
        encoder = _session("vision_encoder.onnx")
        _seen[key] = encoder.run(None, {encoder.get_inputs()[0].name: x})
        del encoder
        while len(_seen) > 2:
            _seen.popitem(last=False)
    _seen.move_to_end(key)
    return _seen[key]


def outline(key: str, img: Image.Image, points: list[tuple[float, float, bool]], box: tuple[float, float, float, float] | None) -> Image.Image:
    """The mask ("L", the picture's size) of what is pointed at. `points`: (x, y, belongs to it), `box`: left, top, right,
    bottom; all from 0 to 1. `key`: names the picture, so the next click on it is quick."""
    global _decoder
    if not installed():
        raise NotInstalled(MISSING)
    if not points and box is None:
        raise ValueError("Click on the product first")
    with _lock:
        seen = _look(key, img)
        if _decoder is None:
            _decoder = _session("prompt_encoder_mask_decoder.onnx")
        at = np.array([[[[x * SIDE, y * SIDE] for x, y, _ in points]]], np.float32) if points else np.zeros((1, 1, 0, 2), np.float32)
        kind = np.array([[[int(good) for *_, good in points]]], np.int64) if points else np.zeros((1, 1, 0), np.int64)
        frame = np.array([[[v * SIDE for v in box]]], np.float32) if box is not None else np.zeros((1, 0, 4), np.float32)
        given = {"input_points": at, "input_labels": kind, "input_boxes": frame}
        given |= {f"image_embeddings.{i}": part for i, part in enumerate(seen)}
        names = [o.name for o in _decoder.get_outputs()]
        found = dict(zip(names, _decoder.run(None, {i.name: given[i.name] for i in _decoder.get_inputs()}), strict=True))
    masks = found["pred_masks"].reshape(-1, *found["pred_masks"].shape[-2:])
    scores = found["iou_scores"].reshape(-1)
    best = masks[_whole(masks, scores) if len(points) == 1 and box is None else int(scores.argmax())]
    # smooth edges: enlarge the scores, not the finished mask
    large = np.asarray(Image.fromarray(best.astype(np.float32), "F").resize(img.size, Image.Resampling.BILINEAR))
    return Image.fromarray((255 / (1 + np.exp(-np.clip(large * 8, -30, 30)))).astype(np.uint8))


def _whole(masks: np.ndarray, scores: np.ndarray) -> int:
    """One click says little: the model answers with a part, a bigger part and the whole. A person who points at a side
    table means the table, not its knob, so the largest answer that is nearly as sure as the best one is taken."""
    sure = scores >= scores.max() - 0.25
    return int(np.where(sure, (masks > 0).reshape(len(masks), -1).sum(axis=1), -1).argmax())
