# The background remover and its licence

| | |
|---|---|
| Model | BiRefNet, lite variant (`swin_v1_tiny`, epoch 232), ONNX, 224,005,088 bytes |
| Code and weights by | https://github.com/ZhengPeng7/BiRefNet |
| Licence | **MIT** for the code and the released weights |
| File from | the model downloads of https://github.com/danielgatis/rembg (its code is MIT too; we use only the file) |
| SHA-256 | `5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333`, checked before the file is used |
| Read on | 2026-12-19 |

The author answers the question of commercial use in the project's own words: "Short answer: yes, the released weights may be
used commercially, provided you comply with the MIT License."

**What we could not check:** this is the author's own statement. The weights were trained on public research data sets (DIS5K among
them) whose own terms we could not read in full. If the company needs certainty, ask a lawyer about this one point.

**Not used:** U2-Net and IS-Net weights (no statement about commercial use) and RMBG from BRIA (not free for commercial use).

It runs on the CPU, about 35 seconds per picture on a laptop, in a process of its own that needs about 5 GB while it works.
To change the model: `cutout.py` (`MODEL_URL`, `MODEL_SHA256`), and write its licence here first.
