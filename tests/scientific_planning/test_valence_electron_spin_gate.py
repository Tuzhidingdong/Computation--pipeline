from __future__ import annotations

from pipeline_contracts.scientific_planning.structure_validators import (
    validate_valence_electron_spin_parity,
)


VALENCE = {"Cu": 11, "Sn": 14, "C": 4, "O": 6, "H": 1}


def test_external_electron_map_and_parity_are_generic_and_reproducible():
    cu20 = {
        "composition": {"Cu": 2, "C": 28, "H": 20, "O": 20},
        "valence_electron_map": VALENCE,
        "charge": 0,
        "multiplicity": 1,
        "pseudopotential_labels": {
            "Cu": "GTH-PBE-q11", "C": "GTH-PBE-q4",
            "O": "GTH-PBE-q6", "H": "GTH-PBE-q1",
        },
    }
    report = validate_valence_electron_spin_parity(cu20)
    assert report["status"] == "PASS"
    assert report["electronic_accounting"]["electrons_after_charge"] == 274


def test_spin_parity_and_exact_pseudopotential_mismatch_are_rejected():
    sncu20 = {
        "composition": {"Cu": 1, "Sn": 1, "C": 28, "H": 20, "O": 21},
        "valence_electron_map": VALENCE,
        "charge": 0,
        "multiplicity": 2,
        "pseudopotential_labels": {
            "Cu": "GTH-PBE-q11", "Sn": "GTH-PBE-q14",
            "C": "GTH-PBE-q4", "O": "GTH-PBE-q6", "H": "GTH-PBE-q1",
        },
        "required_pseudopotential_labels": {"Sn": "GTH-PBE-q14"},
    }
    report = validate_valence_electron_spin_parity(sncu20)
    assert report["status"] == "PASS"
    assert report["electronic_accounting"]["electrons_after_charge"] == 283

    wrong_spin = validate_valence_electron_spin_parity({**sncu20, "multiplicity": 1})
    assert wrong_spin["status"] == "FAIL"
    assert any(item["code"] == "ELECTRON_SPIN_PARITY" for item in wrong_spin["violations"])

    wrong_label = validate_valence_electron_spin_parity({
        **sncu20,
        "pseudopotential_labels": {**sncu20["pseudopotential_labels"], "Sn": "GTH-PBE-q4"},
    })
    assert wrong_label["status"] == "FAIL"
    assert any(item["code"] == "PSEUDOPOTENTIAL_LABEL_EXACT_SN" for item in wrong_label["violations"])


def test_missing_or_extra_pseudopotential_labels_fail_closed():
    request = {
        "composition": {"X": 1, "Y": 2},
        "valence_electron_map": {"X": 1, "Y": 2},
        "charge": 0,
        "multiplicity": 2,
        "pseudopotential_labels": {"X": "PSEUDO-X"},
    }
    report = validate_valence_electron_spin_parity(request)
    assert report["status"] == "FAIL"
    assert any(item["code"] == "PSEUDOPOTENTIAL_LABEL_COVERAGE" for item in report["violations"])
