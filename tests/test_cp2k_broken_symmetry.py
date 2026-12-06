from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest

from pipeline_contracts.calculation_input import CalculationInputError
from pipeline_contracts.calculation_plan import CalculationPlan
from pipeline_contracts.input_backends.cp2k import CP2KCalculationInputBackend


def _orbital_settings(*, nel):
    return {"nel": list(nel), "l": [2, 0], "n": [3, 4]}


def _group(kind_label, atom_indices, *, element="Fe"):
    return {
        "kind_label": kind_label,
        "element": element,
        "atom_indices": list(atom_indices),
        "alpha": _orbital_settings(nel=[1, -1]),
        "beta": _orbital_settings(nel=[-1, -1]),
    }


def _method(*, broken_symmetry=None, uks=True):
    method = {
        "xc": "PBE",
        "basis_set": "DZVP-MOLOPT-SR-GTH",
        "pseudopotential": "GTH-PBE",
        "cutoff_ry": 500,
        "rel_cutoff_ry": 60,
        "charge": 0,
        "multiplicity": 1,
        "uks": uks,
        "center_coordinates": True,
        "cell_periodicity": "NONE",
        "poisson_periodicity": "NONE",
        "poisson_solver": "MT",
        "basis_file_name": "BASIS_MOLOPT",
        "potential_file_name": "GTH_POTENTIALS",
        "kind_definitions": {
            "Fe": {
                "element": "Fe",
                "basis_set": "DZVP-MOLOPT-SR-GTH",
                "potential": "GTH-PBE-q16",
            },
        },
        "scf": {"method": "DIAGONALIZATION", "eps_scf": 1.0e-7, "max_scf": 80},
    }
    if broken_symmetry is not None:
        method["broken_symmetry"] = deepcopy(broken_symmetry)
    return method


def _stage(**overrides):
    stage = {
        "id": "energy",
        "operation": "cp2k.energy",
        "tool_version": "2025.1",
        "output_files": {"cp2k_output": "cp2k.out"},
        "outputs": ["cp2k_output"],
    }
    stage.update(overrides)
    return stage


def _structure():
    return {
        "cell": {
            "a": 18.0,
            "b": 18.0,
            "c": 18.0,
            "alpha": 90.0,
            "beta": 90.0,
            "gamma": 90.0,
        }
    }


class _FakeBuilder:
    def __init__(self):
        self.arguments = None

    def build_finite_system(self, **kwargs):
        self.arguments = dict(kwargs)
        lines = [
            "&GLOBAL",
            "  PROJECT bs-regression",
            f"  RUN_TYPE {kwargs['run_type']}",
            "&END GLOBAL",
            "&FORCE_EVAL",
            "  METHOD QS",
            "  &DFT",
            f"    UKS {'.TRUE.' if kwargs['uks'] else '.FALSE.'}",
            f"    MULTIPLICITY {kwargs['multiplicity']}",
            "  &END DFT",
            "  &SUBSYS",
            "    &CELL",
            "      ABC 18 18 18",
            "      PERIODIC NONE",
            "    &END CELL",
        ]
        for label, definition in kwargs["kind_definitions"].items():
            lines.extend([
                f"    &KIND {label}",
                f"      ELEMENT {definition['element']}",
                f"      BASIS_SET {definition['basis_set']}",
                f"      POTENTIAL {definition['potential']}",
                "    &END KIND",
            ])
        lines.append("    &COORD")
        for kind, x, y, z in kwargs["atoms"]:
            lines.append(f"      {kind} {x:.6f} {y:.6f} {z:.6f}")
        lines.extend([
            "    &END COORD",
            "  &END SUBSYS",
            "&END FORCE_EVAL",
        ])
        return "\n".join(lines) + "\n"


def _generate(monkeypatch, *, method=None, stage=None, atoms=None):
    from pipeline_contracts.input_backends import cp2k as cp2k_backend_module

    monkeypatch.setattr(
        cp2k_backend_module,
        "refine_cp2k_generated_input",
        lambda draft, **_kwargs: {
            "draft": draft,
            "status": "PASS",
            "cp2k_advisor_receipt": {"status": "PASS"},
        },
    )
    builder = _FakeBuilder()
    plan = SimpleNamespace(
        method=method or _method(broken_symmetry=[_group("Fe_alpha", [0]), _group("Fe_beta", [1])]),
        structure=_structure(),
    )
    resolved_atoms = atoms or [
        ("Fe", 0.0, 0.0, 0.0),
        ("Fe", 2.5, 0.0, 0.0),
    ]
    deck = CP2KCalculationInputBackend().generate_input(
        plan,
        stage or _stage(),
        context={"cp2k_builder": builder, "atoms": resolved_atoms},
    )
    return str(deck), builder


def _kind_block(deck, label):
    marker = f"&KIND {label}"
    start = deck.index(marker)
    end = deck.index("&END KIND", start)
    return deck[start:end]


def test_two_site_afm_singlet_generates_complete_uks_kind_bs_deck(monkeypatch):
    groups = [
        _group("Fe_alpha", [0], element="Fe"),
        {
            **_group("Fe_beta", [1], element="Fe"),
            "alpha": _orbital_settings(nel=[-1, 0]),
            "beta": _orbital_settings(nel=[1, 0]),
        },
    ]
    deck, builder = _generate(monkeypatch, method=_method(broken_symmetry=groups))

    assert "UKS .TRUE." in deck
    assert "MULTIPLICITY 1" in deck
    assert "Fe_alpha 0.000000 0.000000 0.000000" in deck
    assert "Fe_beta 2.500000 0.000000 0.000000" in deck
    assert set(builder.arguments["kind_definitions"]) == {"Fe", "Fe_alpha", "Fe_beta"}
    assert builder.arguments["atoms"][0][0] == "Fe_alpha"
    assert builder.arguments["atoms"][1][0] == "Fe_beta"

    for label in ("Fe_alpha", "Fe_beta"):
        block = _kind_block(deck, label)
        assert "ELEMENT Fe" in block
        assert "BASIS_SET DZVP-MOLOPT-SR-GTH" in block
        assert "POTENTIAL GTH-PBE-q16" in block
        assert "&BS" in block
        assert "&ALPHA" in block
        assert "&BETA" in block
        assert "&END ALPHA" in block
        assert "&END BETA" in block
        assert "&END BS" in block

    assert "NEL 1 -1" in _kind_block(deck, "Fe_alpha")
    assert "NEL -1 -1" in _kind_block(deck, "Fe_alpha")
    assert "NEL -1 0" in _kind_block(deck, "Fe_beta")
    assert "NEL 1 0" in _kind_block(deck, "Fe_beta")


def test_stage_method_override_can_supply_only_broken_symmetry(monkeypatch):
    groups = [_group("Fe_alpha", [0]), _group("Fe_beta", [1])]
    deck, _builder = _generate(
        monkeypatch,
        method=_method(),
        stage=_stage(method_overrides={"broken_symmetry": groups}),
    )

    assert "&KIND Fe_alpha" in deck
    assert "&KIND Fe_beta" in deck
    assert deck.count("&BS") == 2


def test_broken_symmetry_plan_validation_accepts_standalone_stage_override():
    from pipeline_contracts.input_backends.cp2k import CP2KCalculationInputBackend

    raw = {
        "schema_version": "1.0",
        "plan_id": "bs-plan",
        "title": "Broken symmetry test",
        "scientific_question": "Explicit initial spin localization",
        "project_root": ".",
        "structure": {"path": "structure.xyz", **_structure()},
        "method": _method(),
        "calculations": [
            _stage(method_overrides={
                "broken_symmetry": [_group("Fe_alpha", [0]), _group("Fe_beta", [1])]
            })
        ],
        "execution": {"backend": "local", "resources": {"mpi_ranks": 4}},
        "analysis": {"operation": "summarize"},
        "quality_gates": {},
        "retry_policy": {},
        "metadata": {},
    }
    plan = CalculationPlan.from_mapping(raw)

    assert CP2KCalculationInputBackend().validate_plan(plan) == []


@pytest.mark.parametrize(
    "mutator, message",
    [
        (lambda groups: groups[0]["alpha"].pop("n"), "missing n"),
        (lambda groups: groups[0]["beta"].update(l=[2]), "same non-zero length"),
        (lambda groups: groups[0]["alpha"].update(n=[-1, 4]), "values must be >= 0"),
    ],
)
def test_missing_or_malformed_orbital_occupations_fail_closed(monkeypatch, mutator, message):
    groups = [_group("Fe_alpha", [0]), _group("Fe_beta", [1])]
    mutator(groups)
    with pytest.raises(CalculationInputError, match=message):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_broken_symmetry_is_rejected_when_uks_is_false(monkeypatch):
    groups = [_group("Fe_alpha", [0]), _group("Fe_beta", [1])]
    with pytest.raises(CalculationInputError, match="requires method.uks=true"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups, uks=False))


def test_atom_index_outside_structure_range_is_rejected(monkeypatch):
    groups = [_group("Fe_alpha", [2])]
    with pytest.raises(CalculationInputError, match="outside the structure atom range"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_declared_element_must_match_the_actual_atom_kind_element(monkeypatch):
    groups = [_group("Fe_alpha", [0], element="O")]
    with pytest.raises(CalculationInputError, match="declares element 'O'.*maps to element 'Fe'"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_atom_indices_may_not_overlap_between_broken_symmetry_groups(monkeypatch):
    groups = [_group("Fe_alpha", [0]), _group("Fe_beta", [0])]
    with pytest.raises(CalculationInputError, match="overlaps another broken-symmetry group"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_atom_indices_may_not_repeat_within_one_group(monkeypatch):
    groups = [_group("Fe_alpha", [0, 0])]
    with pytest.raises(CalculationInputError, match="contains duplicate index"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_kind_label_may_not_collide_with_an_existing_kind(monkeypatch):
    groups = [_group("Fe", [0])]
    with pytest.raises(CalculationInputError, match="conflicts with an existing &KIND"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_broken_symmetry_kind_labels_must_be_unique_case_insensitively(monkeypatch):
    groups = [_group("Fe_alpha", [0]), _group("fe_ALPHA", [1])]
    with pytest.raises(CalculationInputError, match="conflicts with another broken-symmetry KIND"):
        _generate(monkeypatch, method=_method(broken_symmetry=groups))


def test_broken_symmetry_changes_frozen_plan_and_task_parameter_hashes():
    method = _method()
    without_bs = CalculationPlan.from_mapping({
        "schema_version": "1.0",
        "plan_id": "hash-test",
        "title": "Hash test",
        "scientific_question": "Hash explicit spin declaration",
        "project_root": ".",
        "structure": {"path": "structure.xyz", **_structure()},
        "method": method,
        "calculations": [_stage()],
        "execution": {"backend": "local", "resources": {"mpi_ranks": 4}},
        "analysis": {"operation": "summarize"},
        "quality_gates": {},
        "retry_policy": {},
        "metadata": {},
    })
    with_bs_raw = without_bs.as_dict()
    with_bs_raw["method"]["broken_symmetry"] = [
        _group("Fe_alpha", [0]),
        _group("Fe_beta", [1]),
    ]
    with_bs = CalculationPlan.from_mapping(with_bs_raw)

    assert with_bs.sha256 != without_bs.sha256
    backend = CP2KCalculationInputBackend()
    assert (
        backend.compile_initial_tasks(with_bs)[0]["parameter_hash"]
        != backend.compile_initial_tasks(without_bs)[0]["parameter_hash"]
    )
