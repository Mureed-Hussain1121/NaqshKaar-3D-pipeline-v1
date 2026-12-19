"""The background remover's own process:  python -m naqshkaar_dashboard.birefnet MODEL IN OUT [IN OUT ...]

Writes one grey PNG mask per picture. Started by cutout.BiRefNet; on its own it needs about 5 GB while it runs.
"""

from __future__ import annotations

import os
import sys

import numpy as np
from PIL import Image, ImageOps

SIDE = 1024
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)


def main(arguments: list[str]) -> int:
    import onnxruntime as ort

    model, pairs = arguments[0], list(zip(arguments[1::2], arguments[2::2], strict=True))
    options = ort.SessionOptions()
    options.enable_cpu_mem_arena = False  # give memory back between pictures
    options.enable_mem_pattern = False
    options.intra_op_num_threads = max(1, (os.cpu_count() or 2) - 2)
    session = ort.InferenceSession(model, options, providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name
    for source, target in pairs:
        with Image.open(source) as img:
            rgb = ImageOps.exif_transpose(img).convert("RGB")  # upright, like cutout.open_picture
        x = np.asarray(rgb.resize((SIDE, SIDE), Image.Resampling.BILINEAR), np.float32) / 255
        x = ((x - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
        y = session.run(None, {name: x})[-1][0, 0]
        mask = Image.fromarray((255 / (1 + np.exp(-np.clip(y, -30, 30)))).astype(np.uint8))
        # under a temporary name first: a file that exists is a finished mask
        mask.resize(rgb.size, Image.Resampling.BILINEAR).save(f"{target}.part", format="PNG")
        os.replace(f"{target}.part", target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
