"""Reference data: the engines the dashboard knows. `seed` adds missing ones and never overwrites an
engine you have edited (for example a larger max_input_images for your own TRELLIS.2 build)."""

from __future__ import annotations

ENGINES: list[dict] = [
    {
        "code": "trellis2",
        "display_name": "TRELLIS.2 (4B)",
        "supports_multi_image": False,
        "max_input_images": 1,
        "min_vram_gb": 24,
        "default_params": {"seed": 1, "decimation_target": 500000, "texture_size": 2048, "pipeline_type": None},
        "sort_order": 10,
        "notes": "Highest quality, PBR textures. Uses ONE picture: choose the clearest front view. Needs a 24 GB GPU.",
    },
    {
        "code": "trellis",
        "display_name": "TRELLIS (image-large)",
        "supports_multi_image": True,
        "max_input_images": 4,
        "min_vram_gb": 16,
        "default_params": {
            "seed": 1, "ss_steps": 12, "ss_cfg": 7.5, "slat_steps": 12, "slat_cfg": 3.0,
            "simplify": 0.95, "texture_size": 1024, "multi_image_mode": "stochastic",
        },
        "sort_order": 20,
        "notes": "1 to 4 pictures; several views reconstruct hidden sides better. Needs a 16 GB GPU.",
    },
    {
        "code": "mock",
        "display_name": "Mock engine (testing)",
        "supports_multi_image": True,
        "max_input_images": 8,
        "min_vram_gb": None,
        "default_params": {"delay_seconds": 3},
        "sort_order": 999,
        "notes": "Builds a textured box from the first picture. Tests the whole pipeline without a GPU.",
    },
]  # fmt: skip
