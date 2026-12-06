from __future__ import annotations

from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY


VALENCE = {"Cu": 11, "Sn": 14, "C": 4, "O": 6, "H": 1}
PSEUDOPOTENTIALS = {
    "Cu": "GTH-PBE-q11",
    "Sn": "GTH-PBE-q14",
    "C": "GTH-PBE-q4",
    "O": "GTH-PBE-q6",
    "H": "GTH-PBE-q1",
}


def _validate(composition: dict[str, int], multiplicity: int):
    elements = set(composition)
    return MODEL_PLUGIN_REGISTRY.invoke("validate_valence_electron_spin_parity", {
        "composition": composition,
        "valence_electron_map": VALENCE,
        "charge": 0,
        "multiplicity": multiplicity,
        "pseudopotential_labels": {
            element: label
            for element, label in PSEUDOPOTENTIALS.items()
            if element in elements
        },
        "required_pseudopotential_labels": (
            {"Sn": "GTH-PBE-q14"} if "Sn" in elements else {}
        ),
    })


def test_support_cluster_and_complete_model_electronic_layers_are_distinct():
    layers = [
        ("support", "cu20", {"Cu": 2, "C": 28, "H": 20, "O": 20}, 274, [1, 3]),
        ("support", "sncu20", {"Cu": 1, "Sn": 1, "C": 28, "H": 20, "O": 21}, 283, [2]),
        ("cluster", "cu13", {"Cu": 13}, 143, [2, 4, 6]),
        ("complete_model", "cu20", {"Cu": 15, "C": 28, "H": 20, "O": 20}, 417, [2, 4]),
        ("complete_model", "sncu20", {"Cu": 14, "Sn": 1, "C": 28, "H": 20, "O": 21}, 426, [1, 3]),
    ]
    for layer, system, composition, expected_electrons, multiplicities in layers:
        for multiplicity in multiplicities:
            report = _validate(composition, multiplicity)
            assert report["status"] == "PASS", (layer, system, multiplicity, report["violations"])
            assert report["electronic_accounting"]["electrons_after_charge"] == expected_electrons
        wrong_parity = _validate(composition, multiplicities[0] + 1)
        assert wrong_parity["status"] == "FAIL"
        assert any(item["code"] == "ELECTRON_SPIN_PARITY" for item in wrong_parity["violations"])


def test_sn_q14_is_exact_and_missing_pseudopotential_coverage_fails_closed():
    request = {
        "composition": {"Cu": 1, "Sn": 1, "C": 28, "H": 20, "O": 21},
        "valence_electron_map": VALENCE,
        "charge": 0,
        "multiplicity": 2,
        "pseudopotential_labels": dict(PSEUDOPOTENTIALS),
        "required_pseudopotential_labels": {"Sn": "GTH-PBE-q14"},
    }
    wrong_label = MODEL_PLUGIN_REGISTRY.invoke("validate_valence_electron_spin_parity", {
        **request,
        "pseudopotential_labels": {**request["pseudopotential_labels"], "Sn": "GTH-PBE-q4"},
    })
    assert wrong_label["status"] == "FAIL"
    assert any(item["code"] == "PSEUDOPOTENTIAL_LABEL_EXACT_SN" for item in wrong_label["violations"])

    missing = MODEL_PLUGIN_REGISTRY.invoke("validate_valence_electron_spin_parity", {
        "composition": {"X": 1, "Y": 2},
        "valence_electron_map": {"X": 1, "Y": 2},
        "charge": 0,
        "multiplicity": 2,
        "pseudopotential_labels": {"X": "PSEUDO-X"},
    })
    assert missing["status"] == "FAIL"
    assert any(item["code"] == "PSEUDOPOTENTIAL_LABEL_COVERAGE" for item in missing["violations"])
