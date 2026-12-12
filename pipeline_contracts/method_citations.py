"""Deterministic, auditable bibliography resolution for computational methods.

Only curated records are emitted. Unknown method components are reported for
author action; this module never synthesizes DOI, author, or publication data.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any, Mapping, Sequence


@dataclass(frozen=True)
class Citation:
    key: str
    authors: str | None
    title: str | None
    journal: str | None
    year: int | None
    doi: str | None = None
    volume: str | None = None
    pages: str | None = None
    note: str | None = None
    entry_type: str = "article"
    booktitle: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _article(key: str, authors: str, title: str, journal: str, year: int,
             doi: str | None, volume: str | None = None,
             pages: str | None = None, note: str | None = None) -> Citation:
    # BibTeX uses the literal word "and" to separate author names.
    bibtex_authors = re.sub(r";\s*", " and ", authors)
    return Citation(key, bibtex_authors, title, journal, year, doi, volume, pages, note)


# Curated records are intentionally explicit and version-independent unless
# the primary publication itself is software-version-specific.
_SOFTWARE = {
    "cp2k": (
        _article("kuhne2020cp2k",
                 "K{\"u}hne, T. D. and others",
                 "CP2K: An electronic structure and molecular dynamics software package - Quickstep: Efficient and accurate electronic structure calculations",
                 "The Journal of Chemical Physics", 2020, "10.1063/5.0007045", "152", "194103"),
    ),
    "orca": (
        _article("neese2022orca",
                 "Neese, F.",
                 "Software update: The ORCA program system—Version 5.0",
                 "WIREs Computational Molecular Science", 2022, "10.1002/wcms.1606", "12", "e1606"),
        _article("neese2020orca",
                 "Neese, F. and others",
                 "The ORCA quantum chemistry program package",
                 "The Journal of Chemical Physics", 2020, "10.1063/5.0004608", "152", "224108"),
    ),
    "lammps": (
        _article("thompson2022lammps",
                 "Thompson, A. P. and others",
                 "LAMMPS - a flexible simulation tool for particle-based materials modeling at the atomic, meso, and continuum scales",
                 "Computer Physics Communications", 2022, "10.1016/j.cpc.2021.108171", "271", "108171"),
    ),
}

_METHODS = {
    "functional": {
        "pbe": (_article("perdew1996pbe", "Perdew, J. P.; Burke, K.; Ernzerhof, M.",
                         "Generalized Gradient Approximation Made Simple",
                         "Physical Review Letters", 1996, "10.1103/PhysRevLett.77.3865", "77", "3865-3868"),),
        "rpbe": (_article("hammer1999rpbe", "Hammer, B.; Hansen, L. B.; Nørskov, J. K.",
                          "Improved adsorption energetics within density-functional theory using revised Perdew-Burke-Ernzerhof functionals",
                          "Physical Review B", 1999, "10.1103/PhysRevB.59.7413", "59", "7413-7421"),),
        "b3lyp": (
            _article("becke1993b3lyp", "Becke, A. D.",
                     "Density-functional thermochemistry. III. The role of exact exchange",
                     "The Journal of Chemical Physics", 1993, "10.1063/1.464913", "98", "5648-5652"),
            _article("lee1988lyp", "Lee, C.; Yang, W.; Parr, R. G.",
                     "Development of the Colle-Salvetti correlation-energy formula into a functional of the electron density",
                     "Physical Review B", 1988, "10.1103/PhysRevB.37.785", "37", "785-789"),
        ),
        "pbe0": (_article("adamo1999pbe0", "Adamo, C.; Barone, V.",
                           "Toward reliable density functional methods without adjustable parameters: The PBE0 model",
                           "The Journal of Chemical Physics", 1999, "10.1063/1.478522", "110", "6158-6170"),),
        "m062x": (_article("zhao2008m06", "Zhao, Y.; Truhlar, D. G.",
                            "The M06 suite of density functionals for main group thermochemistry, thermochemical kinetics, noncovalent interactions, excited states, and transition elements",
                            "Theoretical Chemistry Accounts", 2008, "10.1007/s00214-007-0310-x", "120", "215-241"),),
        "wb97xd": (_article("chai2008wb97xd", "Chai, J.-D.; Head-Gordon, M.",
                             "Long-range corrected hybrid density functionals with damped atom-atom dispersion corrections",
                             "Physical Chemistry Chemical Physics", 2008, "10.1039/B810189B", "10", "6615-6620"),),
        "wb97xd3": (_article("lin2013wb97xd3", "Lin, Y.-S.; Li, G.-D.; Mao, S.-P.; Chai, J.-D.",
                              "Long-Range Corrected Hybrid Density Functionals with Improved Dispersion Corrections",
                              "Journal of Chemical Theory and Computation", 2013, "10.1021/ct300715s", "9", "263-272"),),
    },
    "dispersion_correction": {
        "d3": (_article("grimme2010d3", "Grimme, S.; Antony, J.; Ehrlich, S.; Krieg, H.",
                         "A consistent and accurate ab initio parametrization of density functional dispersion correction (DFT-D) for the 94 elements H-Pu",
                         "The Journal of Chemical Physics", 2010, "10.1063/1.3382344", "132", "154104"),),
        "d3bj": (_article("grimme2011d3bj", "Grimme, S.; Ehrlich, S.; Goerigk, L.",
                           "Effect of the damping function in dispersion corrected density functional theory",
                           "Journal of Computational Chemistry", 2011, "10.1002/jcc.21759", "32", "1456-1465"),),
        "d4": (_article("caldeweyher2019d4", "Caldeweyher, E. and others",
                         "A generally applicable atomic-charge dependent London dispersion correction",
                         "The Journal of Chemical Physics", 2019, "10.1063/1.5090222", "150", "154122"),),
    },
    "basis_set": {
        "def2": (_article("weigend2005def2", "Weigend, F.; Ahlrichs, R.",
                           "Balanced basis sets of split valence, triple zeta valence and quadruple zeta valence quality for H to Rn",
                           "Physical Chemistry Chemical Physics", 2005, "10.1039/B508541A", "7", "3297-3305"),),
        "molopt": (_article("vandevondele2007molopt", "VandeVondele, J.; Hutter, J.",
                             "Gaussian basis sets for accurate calculations on molecular systems in gas and condensed phases",
                             "The Journal of Chemical Physics", 2007, "10.1063/1.2770708", "127", "114105"),),
    },
    "pseudopotential": {
        "gth": (_article("goedecker1996gth", "Goedecker, S.; Teter, M.; Hutter, J.",
                          "Separable dual-space Gaussian pseudopotentials",
                          "Physical Review B", 1996, "10.1103/PhysRevB.54.1703", "54", "1703-1710"),),
    },
    "solvation_model": {
        "cpcm": (_article("barone1998cpcm", "Barone, V.; Cossi, M.",
                           "Quantum calculation of molecular energies and energy gradients in solution by a conductor solvent model",
                           "The Journal of Physical Chemistry A", 1998, "10.1021/jp9716997", "102", "1995-2001"),),
        "smd": (_article("marenich2009smd", "Marenich, A. V.; Cramer, C. J.; Truhlar, D. G.",
                          "Universal solvation model based on solute electron density and on a continuum model of the solvent defined by the bulk dielectric constant and atomic surface tensions",
                          "The Journal of Physical Chemistry B", 2009, "10.1021/jp810292n", "113", "6378-6396"),),
    },
    "force_field_family": {
        "eam": (_article("daw1984eam", "Daw, M. S.; Baskes, M. I.",
                          "Embedded-atom method: Derivation and application to impurities, surfaces, and other defects in metals",
                          "Physical Review B", 1984, "10.1103/PhysRevB.29.6443", "29", "6443-6453"),),
        "reaxff": (_article("vanduin2001reaxff", "van Duin, A. C. T.; Dasgupta, S.; Lorant, F.; Goddard, W. A.",
                             "ReaxFF: A reactive force field for hydrocarbons",
                             "The Journal of Physical Chemistry A", 2001, "10.1021/jp004368u", "105", "9396-9409"),),
        "mace": (Citation(
            key="batatia2022mace",
            authors="Batatia, I.; Kovács, D. P.; Simm, G. N. C.; Ortner, C.; Csányi, G.",
            title="MACE: Higher Order Equivariant Message Passing Neural Networks for Fast and Accurate Force Fields",
            journal=None,
            booktitle="Advances in Neural Information Processing Systems 35",
            year=2022,
            doi=None,
            volume="35",
            pages=None,
            note="arXiv:2206.07697",
            entry_type="inproceedings",
        ),),
    },
}

# Auxiliary Gaussian basis families use the same primary publications as the corresponding basis family.
_METHODS["aux_basis"] = _METHODS["basis_set"]

_FIELD_ALIASES = {
    "functional": ("functional", "xc_functional", "exchange_correlation", "xc"),
    "dispersion_correction": ("dispersion_correction", "dispersion", "dispersion_model", "vdw_method"),
    "basis_set": ("basis_set", "basis_sets", "orbital_basis", "basis"),
    "pseudopotential": ("pseudopotential", "pseudo_potential", "potential"),
    "aux_basis": ("aux_basis", "auxiliary_basis", "jaux_basis", "caux_basis"),
    "solvation_model": ("solvation_model", "solvation", "solvent_model"),
    "force_field_family": ("force_field_family", "family"),
}
_NONE = {"", "none", "no", "off", "false", "not_applicable", "n/a"}
_NORMALIZE = re.compile(r"[^a-z0-9]+")


def _display_component(value: Any) -> str:
    rendered = str(value).strip()
    if "/" in rendered or "\\" in rendered:
        return rendered.replace("\\", "/").rsplit("/", 1)[-1]
    return rendered


def _norm(value: Any) -> str:
    rendered = str(value).casefold().replace("ω", "w")
    return _NORMALIZE.sub("", rendered)


def _flatten(mapping: Mapping[str, Any]) -> list[tuple[str, Any]]:
    result: list[tuple[str, Any]] = []
    for key, value in mapping.items():
        result.append((str(key), value))
        if isinstance(value, Mapping):
            result.extend(_flatten(value))
    return result


def _lookup(spec: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    keys = {_norm(item) for item in aliases}
    for key, value in _flatten(spec):
        if _norm(key) in keys and value not in (None, ""):
            if isinstance(value, Mapping):
                for member in ("name", "label", "method", "family", "value", "model"):
                    if value.get(member) not in (None, ""):
                        return value[member]
            return value
    return None


def _items(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, Mapping):
        value = [value]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()]


def _match(table: Mapping[str, tuple[Citation, ...]], value: str) -> tuple[Citation, ...] | None:
    token = _norm(value)
    if token in _NONE:
        return ()
    if token in table:
        return table[token]
    if table is _METHODS["basis_set"] and token.startswith("def2"):
        return table["def2"]
    if table is _METHODS["basis_set"] and "molopt" in token:
        return table["molopt"]
    if table is _METHODS["pseudopotential"] and "gth" in token:
        return table["gth"]
    if table is _METHODS["solvation_model"]:
        if token.startswith("cpcm"):
            return table["cpcm"]
        if token.startswith("smd"):
            return table["smd"]
    if table is _METHODS["force_field_family"]:
        if token.startswith("eam"):
            return table["eam"]
        if "reaxff" in token:
            return table["reaxff"]
        if "mace" in token:
            return table["mace"]
    if table is _METHODS["functional"]:
        if token in {"wb97xd3", "wb97xd3bj"}:
            return table["wb97xd3"]
        if token in {"wb97xd", "wb97x d".replace(" ", "")}:
            return table["wb97xd"]
        if token.startswith("m062x"):
            return table["m062x"]
    if table is _METHODS["dispersion_correction"]:
        if token in {"d3bj", "d3bjzero", "d3bj"}:
            return table["d3bj"]
        if token in {"d3", "d3zero"}:
            return table["d3"]
    return None


def _bibtex(citation: Citation) -> str:
    kind = citation.entry_type
    fields = [
        f"  author = {{{citation.authors}}}",
        f"  title = {{{citation.title}}}",
    ]
    if citation.booktitle:
        fields.append(f"  booktitle = {{{citation.booktitle}}}")
    elif citation.journal:
        fields.append(f"  journal = {{{citation.journal}}}")
    fields.append(f"  year = {{{citation.year}}}")
    if citation.volume:
        fields.append(f"  volume = {{{citation.volume}}}")
    if citation.pages:
        fields.append(f"  pages = {{{citation.pages}}}")
    if citation.doi:
        fields.append(f"  doi = {{{citation.doi}}}")
    if citation.note:
        fields.append(f"  note = {{{citation.note}}}")
    return f"@{kind}{{{citation.key},\n" + ",\n".join(fields) + "\n}"


def _custom_citation(item: Mapping[str, Any]) -> Citation | None:
    raw_bibtex = item.get("bibtex")
    if isinstance(raw_bibtex, str) and raw_bibtex.strip():
        match = re.search(r"@\w+\s*\{\s*([^,\s]+)", raw_bibtex)
        if not match:
            raise ValueError("custom_citations bibtex must contain a valid BibTeX entry key")
        key = str(item.get("key") or match.group(1)).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.:+-]+", key):
            raise ValueError("custom_citations BibTeX key contains unsupported characters")
        return Citation(
            key=key,
            authors=str(item["authors"]).strip() if item.get("authors") else None,
            title=str(item["title"]).strip() if item.get("title") else None,
            journal=str(item["journal"]).strip() if item.get("journal") else None,
            year=int(item["year"]) if item.get("year") is not None else None,
            doi=str(item["doi"]).strip() if item.get("doi") else None,
            note=raw_bibtex.strip(), entry_type="custom",
        )
    required = ("key", "authors", "title", "journal", "year")
    missing = [field for field in required if item.get(field) in (None, "")]
    if missing:
        raise ValueError("custom_citations entry is missing: " + ", ".join(missing))
    key = str(item["key"]).strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:+-]+", key):
        raise ValueError("custom_citations.key contains unsupported characters")
    if item.get("doi") and not re.fullmatch(r"10\.\d{4,9}/\S+", str(item["doi"]).strip()):
        raise ValueError("custom_citations.doi must be a DOI identifier without a URL prefix")
    try:
        year = int(item["year"])
    except (TypeError, ValueError) as exc:
        raise ValueError("custom_citations.year must be an integer") from exc
    return Citation(
        key=key,
        authors=str(item["authors"]).strip(),
        title=str(item["title"]).strip(),
        journal=str(item["journal"]).strip(),
        year=year,
        doi=str(item["doi"]).strip() if item.get("doi") else None,
    )


def _markdown(citations: Sequence[Citation]) -> str:
    lines = ["## References", ""]
    for index, item in enumerate(citations, 1):
        if item.entry_type == "custom" and item.note:
            lines.append(f"[{index}] User-supplied BibTeX record: `{item.key}`.")
            continue
        doi = f" DOI: https://doi.org/{item.doi}." if item.doi else ""
        note = f" {item.note}." if item.note and not item.doi else ""
        venue = item.booktitle or item.journal
        details = ", ".join(str(value) for value in (venue, item.year) if value not in (None, ""))
        if item.volume:
            details += f", {item.volume}"
        if item.pages:
            details += f", {item.pages}"
        lines.append(f"[{index}] {item.authors}. {item.title}. *{details}*.{doi}{note}")
    return "\n".join(lines) + "\n"


def resolve_method_citations(engine_name: str | None, spec: Mapping[str, Any] | Any) -> dict[str, Any]:
    """Resolve curated software/method references and explicitly report unknowns."""
    if hasattr(spec, "to_dict"):
        source = spec.to_dict()
    elif hasattr(spec, "__dataclass_fields__"):
        from dataclasses import asdict
        source = asdict(spec)
    else:
        source = dict(spec) if isinstance(spec, Mapping) else {}
    engine = str(engine_name or source.get("engine_name") or source.get("software") or "").casefold()
    if "cp2k" in engine:
        engine = "cp2k"
    elif "orca" in engine:
        engine = "orca"
    elif "lammps" in engine:
        engine = "lammps"
    else:
        engine = ""

    citations: list[Citation] = []
    seen: set[str] = set()

    def add(records: Sequence[Citation]) -> None:
        for record in records:
            if record.key not in seen:
                seen.add(record.key)
                citations.append(record)

    if engine:
        # ORCA 6.x deliberately cites the authoritative published ORCA papers;
        # no ORCA-6 DOI is fabricated.
        add(_SOFTWARE[engine])

    unresolved: list[str] = []
    for field, aliases in _FIELD_ALIASES.items():
        value = _lookup(source, aliases)
        if value is None:
            continue
        raw_items = _items(value)
        for raw in raw_items:
            if _norm(raw) in _NONE:
                continue
            matched = _match(_METHODS[field], raw)
            if matched is None:
                unresolved.append(f"Author action required: supply primary reference for {_display_component(raw)}")
            else:
                add(matched)

    # A specific potential file is distinct from its broad force-field family.
    nested = source.get("force_field") if isinstance(source.get("force_field"), Mapping) else {}
    potential_files = source.get("potential_files") or source.get("potential_file_hashes") or nested.get("files")
    for raw in _items(potential_files):
        if isinstance(potential_files, Mapping):
            names = [_display_component(key) for key in potential_files]
        elif isinstance(potential_files, (list, tuple)):
            names = []
            for item in potential_files:
                if isinstance(item, Mapping):
                    name = item.get("input_name") or item.get("path") or item.get("name")
                    if name:
                        names.append(_display_component(name))
                elif isinstance(item, str) and not re.fullmatch(r"[0-9a-fA-F]{64}", item.strip()):
                    names.append(_display_component(item))
        else:
            names = [_display_component(raw)]
        break
    else:
        names = []
    for name in names:
        unresolved.append(f"Author action required: supply primary reference for {name}")

    custom_values = source.get("custom_citations") or ()
    if isinstance(custom_values, Mapping):
        if "key" in custom_values or "bibtex" in custom_values:
            custom_values = [custom_values]
        else:
            # A mapping may associate a method/potential name directly with its
            # citation record, e.g. {"MY_XC": {"key": ..., "authors": ...}}.
            custom_values = [
                {**dict(value), "applies_to": value.get("applies_to") or target}
                for target, value in custom_values.items()
                if isinstance(value, Mapping)
            ]
    if not isinstance(custom_values, (list, tuple)):
        raise ValueError("custom_citations must be a sequence or mapping")
    custom_targets: set[str] = set()
    for item in custom_values:
        if not isinstance(item, Mapping):
            raise ValueError("custom_citations entries must be objects")
        targets = (
            item.get("applies_to"), item.get("method"), item.get("component"),
            item.get("item"), item.get("name"),
        )
        custom_targets.update(_norm(_display_component(target)) for target in targets if target not in (None, ""))
        citation = _custom_citation(item)
        if citation is not None and citation.key not in seen:
            seen.add(citation.key)
            citations.append(citation)

    # Custom references only resolve unknown components when their target is
    # explicit; otherwise the author-action warning remains fail-honest.
    unresolved = [
        message for message in unresolved
        if _norm(_display_component(message.split(" for ", 1)[-1])) not in custom_targets
    ]
    unresolved = list(dict.fromkeys(unresolved))
    numbers = {item.key: f"[{index}]" for index, item in enumerate(citations, 1)}
    bibtex = "\n\n".join(
        item.note if item.entry_type == "custom" and item.note else _bibtex(item)
        for item in citations
    ) + ("\n" if citations else "")
    references_markdown = (
        _markdown(citations) if citations
        else "## References\n\n_No curated references were resolved._\n"
    )
    return {
        "citations": [item.to_dict() for item in citations],
        "citation_numbers": numbers,
        "references_markdown": references_markdown,
        "bibtex": bibtex,
        "references_bib": bibtex,
        "unresolved_citations": unresolved,
    }


__all__ = ["Citation", "resolve_method_citations"]
