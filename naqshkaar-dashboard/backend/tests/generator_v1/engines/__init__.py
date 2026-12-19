"""Only the mock engine: the others need a GPU."""

from .mock import MockEngine

REGISTRY = {"mock": MockEngine}
