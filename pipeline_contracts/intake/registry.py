"""Exact-version in-memory registry for validated Task Schema Packs."""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .schema import SchemaPack, load_schema_pack


class SchemaPackRegistry:
    """A deterministic registry keyed by the exact (pack ID, pack version) pair."""

    def __init__(self, packs: Iterable[SchemaPack] = ()):
        self._packs: dict[tuple[str, str], SchemaPack] = {}
        for pack in packs:
            self.register(pack)

    def register(self, pack: SchemaPack) -> None:
        if not isinstance(pack, SchemaPack):
            raise TypeError("only validated SchemaPack instances can be registered")
        key = (pack.schema_pack_id, pack.schema_pack_version)
        if key in self._packs:
            raise ValueError(
                f"schema pack already registered: {key[0]}@{key[1]}"
            )
        self._packs[key] = pack

    def get(self, schema_pack_id: str, schema_pack_version: str) -> SchemaPack | None:
        """Return only an exact ID + version match; no latest-version fallback."""
        return self._packs.get((schema_pack_id, schema_pack_version))

    def require(self, schema_pack_id: str, schema_pack_version: str) -> SchemaPack:
        pack = self.get(schema_pack_id, schema_pack_version)
        if pack is None:
            raise KeyError(
                f"schema pack is not registered: {schema_pack_id}@{schema_pack_version}"
            )
        return pack

    def versions(self, schema_pack_id: str) -> tuple[str, ...]:
        return tuple(sorted(
            version for pack_id, version in self._packs if pack_id == schema_pack_id
        ))

    def __len__(self) -> int:
        return len(self._packs)

    @classmethod
    def from_directory(cls, directory: str | Path) -> "SchemaPackRegistry":
        """Load only files explicitly named *.schema-pack.json from one directory."""
        root = Path(directory)
        if not root.is_dir():
            raise NotADirectoryError(f"schema-pack directory does not exist: {root}")
        registry = cls()
        for path in sorted(root.glob("*.schema-pack.json"), key=lambda item: item.name):
            registry.register(load_schema_pack(path))
        return registry
