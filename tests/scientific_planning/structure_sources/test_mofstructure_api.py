from __future__ import annotations

from importlib import metadata

import pytest


def test_pinned_mofstructure_public_api_and_mit_license():
    pytest.importorskip("mofstructure")
    from mofstructure import structure

    assert metadata.version("mofstructure") == "0.1.9.1"
    cls = getattr(structure, "MOFstructure", None)
    assert callable(cls)
    for method in ("get_sbu", "get_ligands", "get_topology", "get_oms"):
        assert callable(getattr(cls, method, None)), method

    package = metadata.metadata("mofstructure")
    classifiers = package.get_all("Classifier") or []
    license_expression = package.get("License-Expression") or ""
    license_field = package.get("License") or ""
    declared_mit = (
        any(item.endswith("MIT License") for item in classifiers)
        or license_expression.strip().upper() == "MIT"
        or license_field.strip().upper() == "MIT"
    )
    assert declared_mit, "installed mofstructure distribution does not declare the expected MIT license"
