"""Pure functions: GLB check, picture conversion, keys, storage. No database."""

import io

import httpx
import pytest
from PIL import Image

from conftest import picture
from helpers import make_glb
from naqshkaar_dashboard import glb, images
from naqshkaar_dashboard.security import KEY_PREFIX, display_prefix, generate_key, hash_key
from naqshkaar_dashboard.storage import Storage


def test_a_complete_glb_passes():
    glb.check_glb(make_glb())


@pytest.mark.parametrize(
    "mutate, reason",
    [
        (lambda b: b[:10], "too short"),
        (lambda b: b"gLTF" + b[4:], "does not start with 'glTF'"),
        (lambda b: b[:4] + (1).to_bytes(4, "little") + b[8:], "version 1"),
        (lambda b: b[:-4], "cut short"),
        (lambda b: b[:16] + b"BIN\x00" + b[20:], "not the JSON"),
    ],
)
def test_a_broken_glb_is_refused_with_a_reason(mutate, reason):
    with pytest.raises(ValueError, match=reason):
        glb.check_glb(mutate(make_glb()))


def test_invalid_json_in_the_scene_chunk_is_refused():
    data = bytearray(make_glb())
    data[20] = ord("}")
    with pytest.raises(ValueError, match="not valid JSON"):
        glb.check_glb(bytes(data))


def test_a_jpeg_becomes_an_rgb_png_of_the_same_size():
    out = images.to_png(picture("JPEG", size=(64, 48)))
    with Image.open(io.BytesIO(out.png)) as img:
        assert (img.format, img.mode, img.size) == ("PNG", "RGB", (64, 48))
    assert (out.width, out.height) == (64, 48) and len(out.sha256) == 64


def test_transparency_is_kept():
    out = images.to_png(picture("PNG", mode="RGBA"))
    with Image.open(io.BytesIO(out.png)) as img:
        assert img.mode == "RGBA"


def test_an_exif_rotation_is_applied_so_the_engine_sees_the_picture_upright():
    out = images.to_png(picture(size=(64, 48), exif_rotate=True))
    assert (out.width, out.height) == (48, 64)


def test_something_that_is_not_a_picture_is_refused():
    with pytest.raises(images.ImageFetchError, match="not a usable image"):
        images.to_png(b"<html>not a picture</html>")


def test_a_picture_larger_than_the_limit_is_refused_while_downloading():
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 5000))
    )
    with pytest.raises(images.ImageFetchError, match="larger than"):
        images.fetch("https://shop.test/big.jpg", client, max_bytes=1000)


def test_a_store_error_is_reported_with_its_status():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(images.ImageFetchError, match="HTTP 404"):
        images.fetch("https://shop.test/gone.jpg", client, max_bytes=1000)


def test_keys_carry_the_prefix_the_generator_demands_and_only_a_hash_is_kept():
    key = generate_key()
    assert key.startswith(KEY_PREFIX) and len(key) > 40
    assert hash_key(key) != key and len(hash_key(key)) == 64
    assert display_prefix(key) == key[:12] and generate_key() != key


def test_storage_writes_atomically_and_refuses_paths_outside_its_root(tmp_path):
    s = Storage(tmp_path)
    s.write("inputs/a.png", b"abc")
    assert s.exists("inputs/a.png") and (tmp_path / "inputs" / "a.png").read_bytes() == b"abc"
    assert not list((tmp_path / "inputs").glob(".tmp-*"))
    with pytest.raises(ValueError, match="escapes"):
        s.path("../outside.txt")
