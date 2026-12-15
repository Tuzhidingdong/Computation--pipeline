from __future__ import annotations

import re

from pipeline_contracts.method_citations import resolve_method_citations


def _keys(result):
    return [item["key"] for item in result["citations"]]


def test_software_and_component_citations_resolve_for_all_engines():
    cp2k = resolve_method_citations("cp2k", {
        "software": "CP2K", "software_version": "2025.2",
        "functional": "PBE", "dispersion_correction": "D3(BJ)",
        "basis_set": "DZVP-MOLOPT-SR-GTH", "pseudopotential": "GTH",
    })
    assert "kuhne2020cp2k" in _keys(cp2k)
    assert "perdew1996pbe" in _keys(cp2k)
    assert "grimme2011d3bj" in _keys(cp2k)
    assert "vandevondele2007molopt" in _keys(cp2k)
    assert "goedecker1996gth" in _keys(cp2k)
    assert "10.1063/5.0007045" in cp2k["bibtex"]
    assert "author = {Perdew, J. P. and Burke, K. and Ernzerhof, M.}" in cp2k["bibtex"]
    assert cp2k["citation_numbers"]["kuhne2020cp2k"] == "[1]"
    assert "[1]" in cp2k["references_markdown"]

    orca5 = resolve_method_citations("orca", {
        "software": "ORCA", "software_version": "5.0.4",
        "functional": "b3lyp", "basis_set": "def2-TZVP",
        "solvation_model": "CPCM(water)",
    })
    orca6 = resolve_method_citations("orca", {
        "software": "ORCA", "software_version": "6.0.1",
    })
    assert {"neese2022orca", "neese2020orca"} <= set(_keys(orca5))
    assert {"neese2022orca", "neese2020orca"} <= set(_keys(orca6))
    assert "10.1002/wcms.1606" in orca6["bibtex"]
    assert "10.1063/5.0004608" in orca6["bibtex"]
    assert "orca6" not in orca6["bibtex"].casefold()
    assert "becke1993b3lyp" in _keys(orca5)
    assert "lee1988lyp" in _keys(orca5)
    assert "weigend2005def2" in _keys(orca5)
    assert "barone1998cpcm" in _keys(orca5)

    lammps = resolve_method_citations("lammps", {
        "software": "LAMMPS", "software_version": "2022",
        "force_field_family": "EAM/alloy",
    })
    assert "thompson2022lammps" in _keys(lammps)
    assert "daw1984eam" in _keys(lammps)
    assert "10.1016/j.cpc.2021.108171" in lammps["bibtex"]


def test_method_aliases_case_normalization_and_reference_deduplication():
    result = resolve_method_citations("orca", {
        "functional": "wB97X-D3",
        "dispersion_correction": "d3(bj)",
        "basis_set": "DEF2-SVP",
        "solvation_model": "smd(water)",
    })
    assert _keys(result).count("lin2013wb97xd3") == 1
    assert _keys(result).count("grimme2011d3bj") == 1
    assert "weigend2005def2" in _keys(result)
    assert "marenich2009smd" in _keys(result)
    assert "10.1021/ct300715s" in result["bibtex"]
    mace = resolve_method_citations("lammps", {"force_field_family": "MACE"})
    assert "batatia2022mace" in _keys(mace)
    mace_entry_match = re.search(
        r"(?ims)^@inproceedings\{\s*batatia2022mace\s*,.*?^\}",
        mace["bibtex"],
    )
    assert mace_entry_match is not None
    mace_entry = mace_entry_match.group(0).casefold()
    assert "booktitle =" in mace_entry
    assert "arxiv:2206.07697" in mace_entry
    assert "journal =" not in mace_entry
    assert "doi =" not in mace_entry

    lammps = resolve_method_citations("lammps", {"force_field_family": "EAM/alloy"})
    assert "10.1016/j.cpc.2021.108171" in lammps["bibtex"]
    assert list(result["citation_numbers"].values()) == [
        f"[{index}]" for index in range(1, len(result["citations"]) + 1)
    ]


def test_unknown_methods_and_specific_potential_files_fail_honestly():
    result = resolve_method_citations("lammps", {
        "force_field_family": "custom reactive CuSn potential",
        "potential_files": [{"input_name": "Cu.eam.alloy", "sha256": "f" * 64}],
        "functional": "MY_PRIVATE_XC",
    })
    assert any("custom reactive CuSn potential" in item for item in result["unresolved_citations"])
    assert any("Cu.eam.alloy" in item for item in result["unresolved_citations"])
    assert any("MY_PRIVATE_XC" in item for item in result["unresolved_citations"])
    assert "10." not in "\n".join(
        citation.get("doi") or "" for citation in result["citations"]
        if citation["key"] not in {"thompson2022lammps"}
    )
    assert all("Author action required: supply primary reference for" in item
               for item in result["unresolved_citations"])


def test_custom_citations_accept_structured_fields_or_user_bibtex():
    result = resolve_method_citations("cp2k", {
        "functional": "user-functional",
        "custom_citations": [
            {
                "key": "userFunctional2024",
                "applies_to": "user-functional",
                "authors": "Researcher, A.",
                "title": "A user-supplied functional reference",
                "journal": "Journal of User Methods",
                "year": 2024,
                "doi": "10.1234/user.2024.1",
            },
            {
                "key": "customBib",
                "bibtex": "@article{customBib, author={A. Author}, title={A supplied record}, journal={Example Journal}, year={2023}}",
            },
        ],
    })
    assert "userFunctional2024" in _keys(result)
    assert "customBib" in _keys(result)
    assert "10.1234/user.2024.1" in result["bibtex"]
    assert "@article{customBib" in result["bibtex"]
    assert not any("user-functional" in item for item in result["unresolved_citations"])


def test_custom_citations_can_be_keyed_by_unresolved_method_name():
    result = resolve_method_citations("orca", {
        "functional": "MY_PRIVATE_XC",
        "custom_citations": {
            "MY_PRIVATE_XC": {
                "key": "privateFunctionalReference",
                "authors": "Researcher, B.",
                "title": "Primary reference for a custom functional",
                "journal": "Example Computational Journal",
                "year": 2025,
            },
        },
    })
    assert "privateFunctionalReference" in _keys(result)
    assert result["unresolved_citations"] == []


def test_unicode_functional_aliases_and_windows_potential_paths_are_normalized_safely():
    result = resolve_method_citations("orca", {
        "functional": "ωB97X-D",
        "potential_files": r"C:\private\models\Cu.eam.alloy",
    })
    assert "chai2008wb97xd" in _keys(result)
    assert any(item.endswith("Cu.eam.alloy") for item in result["unresolved_citations"])
    assert all("private" not in item for item in result["unresolved_citations"])
