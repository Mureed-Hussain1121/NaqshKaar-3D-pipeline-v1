"""Reference data: the engines the dashboard knows. `seed` adds missing ones, brings a row that still has exactly the
former values up to date, and never touches an engine you have edited."""

from __future__ import annotations

ENGINES: list[dict] = [
    {
        "code": "trellis2",
        "display_name": "TRELLIS.2 (4B)",
        "supports_multi_image": False,
        "max_input_images": 1,
        "min_vram_gb": 16,
        # What each one does: docs/GPU_WORKER_SETUP.md. Steps and guidance left at null are the model's own.
        "default_params": {
            "seed": 1, "pipeline_type": "1024_cascade", "rough_shapes": 12, "texture_size": 4096,
            "decimation_target": 500000, "ss_steps": None, "ss_guidance": None, "shape_steps": None,
            "shape_guidance": None, "tex_steps": None, "tex_guidance": None, "several_pictures": None,
        },
        "sort_order": 10,
        "notes": "Highest quality, PBR textures. Tries 12 rough shapes and finishes the two whose proportions fit best. "
                 "Uses one picture. Written for a 16 GB GPU; not yet measured on one.",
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

#: What `seed` once wrote. A row that still holds all of it was never edited and may be brought up to date.
FORMER: dict[str, list[dict]] = {
    "trellis2": [
        {
            "min_vram_gb": 24,
            "default_params": {"seed": 1, "decimation_target": 500000, "texture_size": 2048, "pipeline_type": None},
            "notes": "Highest quality, PBR textures. Uses ONE picture: choose the clearest front view. Needs a 24 GB GPU.",
        }
    ],
}
