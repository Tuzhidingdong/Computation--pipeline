"""Deterministic RDKit ETKDGv3 molecular conformer ensemble builder."""
from __future__ import annotations

import hashlib
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping

_OPERATION_ID = "build_molecular_conformer"
_RESULT_SCHEMA = "molecular_conformer_result/1.0.0"
_ENGINES = ["orca", "cp2k", "lammps"]
_MAX_CONFORMERS = 256
_MAX_SEED = 2_147_483_646
_MAX_INPUT_BYTES = 20 * 1024 * 1024


def _result(status: str, code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "schema_version": _RESULT_SCHEMA,
        "operation_id": _OPERATION_ID,
        "status": status,
        "errors": [{"code": code, "message": message}],
        "compatible_calculation_engines": list(_ENGINES),
        **extra,
    }


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _finite(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


def _input(recipe: Mapping[str, Any]):
    raw = recipe.get("input", recipe.get("source"))
    if raw is None and isinstance(recipe.get("smiles"), str):
        raw = {"format": "smiles", "value": recipe["smiles"]}
    if not isinstance(raw, Mapping):
        return None, _result("BLOCKED", "MOLECULAR_INPUT_REQUIRED", "recipe.input must identify one SMILES, SDF or MOL2 source.")
    fmt = str(raw.get("format") or "").strip().casefold()
    path_value = raw.get("path")
    if not fmt and isinstance(path_value, str):
        suffix = Path(path_value).suffix.casefold().lstrip(".")
        fmt = "smiles" if suffix in {"smi", "smiles"} else suffix
    if fmt == "smi":
        fmt = "smiles"
    if fmt not in {"smiles", "sdf", "mol2"}:
        return None, _result("BLOCKED", "UNSUPPORTED_INPUT_FORMAT", "input.format must be smiles, sdf or mol2.")
    if fmt == "smiles":
        smiles = raw.get("smiles", raw.get("value"))
        if not isinstance(smiles, str) or not smiles.strip() or "\n" in smiles or "\r" in smiles:
            return None, _result("BLOCKED", "INVALID_SMILES_INPUT", "SMILES must be one non-empty line.")
        value = smiles.strip()
        return {"format": fmt, "smiles": value, "sha256": _sha(value.encode("utf-8"))}, None
    if not isinstance(path_value, str) or not path_value.strip():
        return None, _result("BLOCKED", "MOLECULAR_SOURCE_PATH_REQUIRED", f"input.path is required for {fmt.upper()}.")
    try:
        path = Path(path_value).expanduser().resolve(strict=True)
        if not path.is_file() or not 0 < path.stat().st_size <= _MAX_INPUT_BYTES:
            raise OSError("source must be a non-empty regular file no larger than 20 MiB")
        payload = path.read_bytes()
    except OSError as exc:
        return None, _result("BLOCKED", "MOLECULAR_SOURCE_UNREADABLE", f"Cannot read molecular source: {exc}")
    return {"format": fmt, "path": path, "source_path": str(path), "sha256": _sha(payload)}, None


def _openbabel_options(recipe: Mapping[str, Any]):
    raw = recipe.get("openbabel", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        return None, _result("BLOCKED", "INVALID_OPENBABEL_OPTIONS", "recipe.openbabel must be an object.")
    top_ph, nested_ph = "ph" in recipe, "ph" in raw
    if top_ph and nested_ph and recipe["ph"] != raw["ph"]:
        return None, _result("BLOCKED", "CONFLICTING_PH_VALUES", "recipe.ph and recipe.openbabel.ph must agree.")
    ph_requested = top_ph or nested_ph
    ph = recipe.get("ph") if top_ph else raw.get("ph")
    if ph_requested and (not _finite(ph) or not 0 <= float(ph) <= 14):
        return None, _result("BLOCKED", "INVALID_PH_VALUE", "Explicit pH must be a finite value from 0 through 14.")
    top_output_format = recipe.get("output_format")
    nested_output_format = raw.get("output_format")
    if "output_format" in recipe and "output_format" in raw:
        normalized_top = None if top_output_format is None else str(top_output_format).strip().casefold()
        normalized_nested = None if nested_output_format is None else str(nested_output_format).strip().casefold()
        if normalized_top != normalized_nested:
            return None, _result(
                "BLOCKED", "CONFLICTING_OUTPUT_FORMATS",
                "recipe.output_format and recipe.openbabel.output_format must agree when both are supplied.",
            )
    output_format = nested_output_format if "output_format" in raw else top_output_format
    if output_format is not None:
        output_format = str(output_format).strip().casefold()
        if output_format not in {"sdf", "mol2", "pdb", "xyz"}:
            return None, _result("BLOCKED", "UNSUPPORTED_OUTPUT_FORMAT", "Open Babel output_format must be sdf, mol2, pdb or xyz.")
    executable = raw.get("executable", "obabel")
    if not isinstance(executable, str) or not executable.strip():
        return None, _result("BLOCKED", "INVALID_OPENBABEL_EXECUTABLE", "Open Babel executable must be a non-empty string.")
    requested = ph_requested or (output_format is not None and output_format != "sdf")
    executable_path = shutil.which(executable) if requested else None
    if requested and not executable_path:
        return None, _result("BLOCKED", "OPENBABEL_NOT_INSTALLED", "obabel is required for explicitly requested pH preprocessing or non-SDF conversion; no fallback was attempted.")
    return {
        "requested": requested,
        "ph_requested": ph_requested,
        "ph": float(ph) if ph_requested else None,
        "output_format": output_format,
        "executable": executable_path,
    }, None


def _run_obabel(command: list[str], expected_output: Path):
    try:
        proc = subprocess.run(command, capture_output=True, text=True, check=False, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Open Babel execution failed: {type(exc).__name__}: {exc}"
    if proc.returncode:
        detail = (proc.stderr or proc.stdout or "no diagnostic output").strip()
        return False, f"Open Babel exited with {proc.returncode}: {detail[:1200]}"
    if not expected_output.is_file() or expected_output.stat().st_size == 0:
        return False, "Open Babel returned success without a non-empty output file."
    return True, (proc.stderr or "").strip()


def _load_molecule(source: Mapping[str, Any], Chem: Any, processed_sdf: Path | None = None):
    fmt = "sdf" if processed_sdf is not None else source["format"]
    path = processed_sdf if processed_sdf is not None else source.get("path")
    if fmt == "smiles":
        molecule = Chem.MolFromSmiles(source["smiles"], sanitize=True)
    elif fmt == "sdf":
        records = list(Chem.SDMolSupplier(str(path), removeHs=False, sanitize=True, strictParsing=True))
        if len(records) != 1 or records[0] is None:
            return None, _result("FAILED_VALIDATION", "SDF_RECORD_COUNT_OR_PARSE_ERROR", "SDF must contain exactly one valid molecule.")
        molecule = records[0]
    else:
        molecule = Chem.MolFromMol2File(str(path), removeHs=False, sanitize=True, cleanupSubstructures=True)
    if molecule is None or molecule.GetNumAtoms() == 0:
        return None, _result("FAILED_VALIDATION", "MOLECULAR_SOURCE_PARSE_FAILED", f"RDKit could not parse a non-empty {fmt.upper()} graph.")
    Chem.AssignStereochemistry(molecule, cleanIt=True, force=True)
    return molecule, None


def _stereo(molecule: Any, Chem: Any) -> dict[int, str]:
    """Return assigned tetrahedral CIP labels keyed by atom index."""
    centers = Chem.FindMolChiralCenters(molecule, includeUnassigned=True, includeCIP=True, useLegacyImplementation=False)
    return {int(i): str(label) for i, label in centers if label != "?"}


def _stereo_double_bonds(molecule: Any) -> dict[int, str]:
    """Return explicit E/Z (or cis/trans) bond stereo tags keyed by bond index."""
    unassigned = {"STEREONONE", "STEREOANY"}
    return {
        int(bond.GetIdx()): str(bond.GetStereo())
        for bond in molecule.GetBonds()
        if str(bond.GetStereo()) not in unassigned
    }


def _bond_report(molecule: Any, tolerance: float, Chem: Any):
    conf, table = molecule.GetConformer(0), Chem.GetPeriodicTable()
    factors = {
        Chem.BondType.SINGLE: 1.0,
        Chem.BondType.DOUBLE: 0.90,
        Chem.BondType.TRIPLE: 0.84,
        Chem.BondType.AROMATIC: 0.93,
    }
    rows = []
    for index, bond in enumerate(molecule.GetBonds()):
        i, j = int(bond.GetBeginAtomIdx()), int(bond.GetEndAtomIdx())
        a, b = conf.GetAtomPosition(i), conf.GetAtomPosition(j)
        length = math.sqrt((a.x-b.x)**2 + (a.y-b.y)**2 + (a.z-b.z)**2)
        radii = table.GetRcovalent(molecule.GetAtomWithIdx(i).GetAtomicNum()) + table.GetRcovalent(molecule.GetAtomWithIdx(j).GetAtomicNum())
        reference = float(radii) * factors.get(bond.GetBondType(), 1.0)
        lower, upper = max(0.35, reference-tolerance), reference+tolerance
        passed = math.isfinite(length) and lower <= length <= upper
        rows.append({
            "bond_index": index,
            "atom_indices": [i, j],
            "bond_type": str(bond.GetBondType()),
            "length_angstrom": float(length),
            "reference_length_angstrom": float(reference),
            "accepted_range_angstrom": [float(lower), float(upper)],
            "status": "PASS" if passed else "FAIL",
        })
    return {
        "status": "PASS" if all(row["status"] == "PASS" for row in rows) else "FAIL",
        "bond_count": len(rows),
        "tolerance_angstrom": float(tolerance),
        "bonds": rows,
    }


def _rmsd(left: Any, right: Any, Chem: Any, rdMolAlign: Any) -> float:
    a, b = Chem.RemoveHs(Chem.Mol(left)), Chem.RemoveHs(Chem.Mol(right))
    if a.GetNumAtoms() == 0:
        a, b = Chem.Mol(left), Chem.Mol(right)
    return float(rdMolAlign.GetBestRMS(a, b, prbId=0, refId=0))


def _structure(molecule: Any, charge: int, multiplicity: int):
    conf = molecule.GetConformer(0)
    return {
        "species": [atom.GetSymbol() for atom in molecule.GetAtoms()],
        "positions_angstrom": [
            [float(p.x), float(p.y), float(p.z)]
            for p in (conf.GetAtomPosition(i) for i in range(molecule.GetNumAtoms()))
        ],
        "periodic_boundary_conditions": [False, False, False],
        "charge": int(charge),
        "spin_multiplicity": int(multiplicity),
        "bonds": [
            {
                "atom_indices": [int(b.GetBeginAtomIdx()), int(b.GetEndAtomIdx())],
                "bond_type": str(b.GetBondType()),
                "aromatic": bool(b.GetIsAromatic()),
                "stereo": str(b.GetStereo()),
            }
            for b in molecule.GetBonds()
        ],
    }


def _validate_recipe(recipe: Mapping[str, Any]):
    source, error = _input(recipe)
    if error:
        return None, error
    n = recipe.get("n_conformers")
    seed = recipe.get("random_seed")
    ff = recipe.get("force_field")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= _MAX_CONFORMERS:
        return None, _result("BLOCKED", "INVALID_N_CONFORMERS", "n_conformers must be an integer from 1 through 256.")
    if isinstance(seed, bool) or not isinstance(seed, int) or not 1 <= seed <= _MAX_SEED:
        return None, _result("BLOCKED", "INVALID_RANDOM_SEED", "random_seed must be an RDKit-compatible positive integer.")
    if ff not in {"MMFF94s", "UFF"}:
        return None, _result("BLOCKED", "FORCE_FIELD_REQUIRED", "force_field must explicitly be MMFF94s or UFF.")
    top_k = recipe.get("top_k", min(5, n))
    rmsd = recipe.get("rmsd_threshold_angstrom", 0.5)
    tolerance = recipe.get("bond_length_tolerance_angstrom", 0.55)
    iterations = recipe.get("max_iterations", 500)
    if isinstance(top_k, bool) or not isinstance(top_k, int) or not 1 <= top_k <= n:
        return None, _result("BLOCKED", "INVALID_TOP_K", "top_k must be between 1 and n_conformers.")
    if not _finite(rmsd) or not 0 < float(rmsd) <= 5:
        return None, _result("BLOCKED", "INVALID_RMSD_THRESHOLD", "RMSD threshold must be finite and in (0,5].")
    if not _finite(tolerance) or not 0.05 <= float(tolerance) <= 2:
        return None, _result("BLOCKED", "INVALID_BOND_LENGTH_TOLERANCE", "Bond-length tolerance must be between 0.05 and 2 angstrom.")
    if isinstance(iterations, bool) or not isinstance(iterations, int) or not 1 <= iterations <= 10000:
        return None, _result("BLOCKED", "INVALID_MAX_ITERATIONS", "max_iterations must be an integer from 1 through 10000.")
    babel, error = _openbabel_options(recipe)
    if error:
        return None, error
    if babel["output_format"] is not None and not recipe.get("output_dir"):
        return None, _result("BLOCKED", "OUTPUT_DIRECTORY_REQUIRED", "output_dir is required when output_format is explicitly requested.")
    charge = recipe.get("charge")
    if charge is not None and (isinstance(charge, bool) or not isinstance(charge, int)):
        return None, _result("BLOCKED", "INVALID_DECLARED_CHARGE", "charge must be an integer.")
    if "multiplicity" in recipe and "spin_multiplicity" in recipe and recipe["multiplicity"] != recipe["spin_multiplicity"]:
        return None, _result("BLOCKED", "CONFLICTING_MULTIPLICITY_FIELDS", "multiplicity and spin_multiplicity must agree.")
    multiplicity = recipe.get("multiplicity", recipe.get("spin_multiplicity"))
    if multiplicity is not None and (isinstance(multiplicity, bool) or not isinstance(multiplicity, int) or multiplicity < 1):
        return None, _result("BLOCKED", "INVALID_DECLARED_MULTIPLICITY", "multiplicity must be a positive integer.")
    return {
        "source": source, "n": n, "seed": seed, "force_field": ff, "top_k": top_k,
        "rmsd": float(rmsd), "tolerance": float(tolerance), "iterations": iterations,
        "babel": babel, "charge": charge, "multiplicity": multiplicity,
    }, None


def build_molecular_conformer(recipe: Mapping[str, Any]) -> dict[str, Any]:
    """Build a deterministic, review-only conformer ensemble from a molecular recipe."""
    if not isinstance(recipe, Mapping):
        return _result("BLOCKED", "INVALID_RECIPE", "recipe must be a mapping.")
    cfg, error = _validate_recipe(recipe)
    if error:
        return error
    try:
        from rdkit import Chem, rdBase
        from rdkit.Chem import AllChem, rdMolAlign, rdMolDescriptors
    except ImportError as exc:
        return _result("BLOCKED", "RDKIT_NOT_INSTALLED", f"RDKit is required: {exc}")

    source, babel = cfg["source"], cfg["babel"]
    with tempfile.TemporaryDirectory(prefix="pipeline-rdkit-conformer-") as temp_dir:
        scratch = Path(temp_dir)
        processed_sdf = None
        babel_diagnostic = ""
        processed_sha = None
        if babel["ph_requested"]:
            if source["format"] == "smiles":
                input_path = scratch / "source.smi"
                input_path.write_text(source["smiles"] + "\tstructure\n", encoding="utf-8")
                input_format = "smi"
            else:
                input_path = source["path"]
                input_format = source["format"]
            processed_sdf = scratch / "protonated.sdf"
            command = [
                babel["executable"], f"-i{input_format}", str(input_path),
                "-osdf", "-O", str(processed_sdf), "-p", f"{babel['ph']:g}",
            ]
            ok, babel_diagnostic = _run_obabel(command, expected_output=processed_sdf)
            if not ok:
                return _result("BLOCKED", "OPENBABEL_PREPROCESS_FAILED", babel_diagnostic)
            processed_sha = _sha(processed_sdf.read_bytes())

        molecule, error = _load_molecule(source, Chem, processed_sdf)
        if error:
            return error
        molecule = Chem.RemoveHs(molecule, sanitize=True)
        Chem.AssignStereochemistry(molecule, cleanIt=True, force=True)
        canonical_smiles = Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)
        stereo_before = _stereo(molecule, Chem)
        stereo_double_bonds_before = _stereo_double_bonds(molecule)
        formal_charge = int(Chem.GetFormalCharge(molecule))
        if cfg["charge"] is not None and cfg["charge"] != formal_charge:
            return _result(
                "FAILED_VALIDATION", "FORMAL_CHARGE_MISMATCH",
                f"Declared charge {cfg['charge']} does not match graph charge {formal_charge}.",
                charge_validation={"declared": cfg["charge"], "observed": formal_charge},
            )

        electron_count = sum(atom.GetAtomicNum() for atom in Chem.AddHs(Chem.Mol(molecule)).GetAtoms()) - formal_charge
        if electron_count <= 0:
            return _result("FAILED_VALIDATION", "INVALID_ELECTRON_COUNT", "Electron count is not positive.")
        inferred_multiplicity = 1 if electron_count % 2 == 0 else 2
        multiplicity = cfg["multiplicity"] or inferred_multiplicity
        if (electron_count + multiplicity) % 2 != 1 or multiplicity > electron_count + 1:
            return _result(
                "FAILED_VALIDATION", "SPIN_MULTIPLICITY_PARITY_MISMATCH",
                "Spin multiplicity is incompatible with total electron-count parity.",
                spin_validation={"electron_count": electron_count, "multiplicity": multiplicity, "status": "FAIL"},
            )

        molecule = Chem.AddHs(molecule)
        if cfg["force_field"] == "MMFF94s":
            if not AllChem.MMFFHasAllMoleculeParams(molecule):
                return _result("BLOCKED", "MMFF94S_PARAMETERS_UNAVAILABLE", "MMFF94s parameters are unavailable; no UFF substitution was made.")
        elif not AllChem.UFFHasAllMoleculeParams(molecule):
            return _result("BLOCKED", "UFF_PARAMETERS_UNAVAILABLE", "UFF parameters are unavailable for this molecule.")

        seeds = [((cfg["seed"] - 1 + i) % _MAX_SEED) + 1 for i in range(cfg["n"])]
        rows, embed_failures, optimize_failures = [], [], []
        for index, conformer_seed in enumerate(seeds):
            candidate = Chem.Mol(molecule)
            params = AllChem.ETKDGv3()
            params.randomSeed = int(conformer_seed)
            params.numThreads = 1
            params.enforceChirality = True
            params.clearConfs = True
            conf_id = int(AllChem.EmbedMolecule(candidate, params))
            if conf_id < 0:
                embed_failures.append(conformer_seed)
                continue
            if cfg["force_field"] == "MMFF94s":
                converged = AllChem.MMFFOptimizeMolecule(candidate, mmffVariant="MMFF94s", maxIters=cfg["iterations"], confId=conf_id)
                props = AllChem.MMFFGetMoleculeProperties(candidate, mmffVariant="MMFF94s")
                force_field = AllChem.MMFFGetMoleculeForceField(candidate, props, confId=conf_id) if props is not None else None
            else:
                converged = AllChem.UFFOptimizeMolecule(candidate, maxIters=cfg["iterations"], confId=conf_id)
                force_field = AllChem.UFFGetMoleculeForceField(candidate, confId=conf_id)
            if force_field is None or converged != 0:
                optimize_failures.append(conformer_seed)
                continue
            energy = float(force_field.CalcEnergy())
            if not math.isfinite(energy):
                optimize_failures.append(conformer_seed)
                continue

            stereo_copy = Chem.Mol(candidate)
            Chem.AssignStereochemistryFrom3D(stereo_copy, confId=conf_id, replaceExistingTags=True)
            Chem.AssignStereochemistry(stereo_copy, cleanIt=True, force=True)
            stereo_readback = Chem.RemoveHs(stereo_copy)
            observed_stereo = _stereo(stereo_readback, Chem)
            observed_stereo_double_bonds = _stereo_double_bonds(stereo_readback)
            tetrahedral_stereo_ok = all(
                observed_stereo.get(i) == label
                for i, label in stereo_before.items()
            )
            double_bond_stereo_ok = all(
                observed_stereo_double_bonds.get(i) == label
                for i, label in stereo_double_bonds_before.items()
            )
            if not tetrahedral_stereo_ok or not double_bond_stereo_ok:
                optimize_failures.append(conformer_seed)
                continue
            bond_report = _bond_report(candidate, cfg["tolerance"], Chem)
            coordinates_finite = all(
                math.isfinite(float(value))
                for point in candidate.GetConformer(conf_id).GetPositions()
                for value in point
            )
            if not coordinates_finite or bond_report["status"] != "PASS":
                optimize_failures.append(conformer_seed)
                continue
            rows.append({
                "molecule": candidate, "seed": conformer_seed, "energy": energy,
                "bond_report": bond_report,
                "stereo_report": {
                    "status": "PASS",
                    "input_assigned_centers": stereo_before,
                    "observed_3d_centers": observed_stereo,
                    "input_assigned_double_bonds": stereo_double_bonds_before,
                    "observed_3d_double_bonds": observed_stereo_double_bonds,
                },
                "generation_index": index,
            })

        if not rows:
            return _result(
                "FAILED_VALIDATION", "NO_VALID_OPTIMIZED_CONFORMERS",
                "No ETKDGv3 conformer converged and passed coordinate, bond-length and stereochemistry checks.",
                generation={
                    "requested": cfg["n"], "embedding_failed_seeds": embed_failures,
                    "optimization_or_validation_failed_seeds": optimize_failures,
                },
            )
        rows.sort(key=lambda item: (item["energy"], item["seed"]))
        unique, duplicates = [], []
        for row in rows:
            duplicate = None
            best_rmsd = None
            for prior in unique:
                value = _rmsd(row["molecule"], prior["molecule"], Chem, rdMolAlign)
                if best_rmsd is None or value < best_rmsd:
                    best_rmsd = value
                if value < cfg["rmsd"]:
                    duplicate = prior["seed"]
                    break
            if duplicate is None:
                unique.append(row)
            else:
                duplicates.append({
                    "seed": row["seed"],
                    "duplicate_of_seed": duplicate,
                    "rmsd_angstrom": float(best_rmsd or 0.0),
                })

        selected = unique[:cfg["top_k"]]
        top = []
        for rank, row in enumerate(selected, 1):
            top.append({
                "rank": rank,
                "conformer_id": f"conformer-{rank:04d}",
                "random_seed": int(row["seed"]),
                "energy_kcal_mol": float(row["energy"]),
                "force_field": cfg["force_field"],
                "optimization_converged": True,
                "structure": _structure(row["molecule"], formal_charge, multiplicity),
                "bond_length_validation": row["bond_report"],
                "stereochemistry_validation": row["stereo_report"],
            })

        artifacts = []
        output_dir = recipe.get("output_dir")
        if output_dir is not None:
            if not isinstance(output_dir, (str, Path)) or not str(output_dir).strip():
                return _result("BLOCKED", "INVALID_OUTPUT_DIRECTORY", "output_dir must be a non-empty path.")
            name = recipe.get("output_name", "molecular_conformers.sdf")
            if not isinstance(name, str) or not name.strip() or Path(name).name != name or Path(name).suffix.casefold() != ".sdf":
                return _result("BLOCKED", "INVALID_OUTPUT_NAME", "output_name must be a file name ending in .sdf.")
            created_paths: list[Path] = []
            outputs_complete = False
            try:
                folder = Path(output_dir).expanduser().resolve()
                folder.mkdir(parents=True, exist_ok=True)
                sdf_path = folder / name
                fmt = babel["output_format"]
                converted = sdf_path.with_suffix("." + fmt) if fmt and fmt != "sdf" else None
                # Preflight every destination before creating any output. In
                # particular, a pre-existing converted file must not leave a
                # newly written SDF behind when this request is blocked.
                if sdf_path.exists():
                    return _result("BLOCKED", "OUTPUT_ALREADY_EXISTS", f"Refusing to overwrite {sdf_path}.")
                if converted is not None and converted.exists():
                    return _result("BLOCKED", "OUTPUT_ALREADY_EXISTS", f"Refusing to overwrite {converted}.")
                created_paths.append(sdf_path)
                writer = Chem.SDWriter(str(sdf_path))
                try:
                    for rank, row in enumerate(selected, 1):
                        out_mol = Chem.Mol(row["molecule"])
                        out_mol.SetProp("pipeline_rank", str(rank))
                        out_mol.SetProp("pipeline_random_seed", str(row["seed"]))
                        out_mol.SetProp("pipeline_energy_kcal_mol", f"{row['energy']:.12g}")
                        out_mol.SetProp("pipeline_force_field", cfg["force_field"])
                        out_mol.SetProp("pipeline_charge", str(formal_charge))
                        out_mol.SetProp("pipeline_spin_multiplicity", str(multiplicity))
                        writer.write(out_mol, confId=0)
                finally:
                    writer.close()
                artifacts.append({"path": str(sdf_path), "format": "sdf", "sha256": _sha(sdf_path.read_bytes()), "size_bytes": sdf_path.stat().st_size})
                if converted is not None:
                    created_paths.append(converted)
                    ok, detail = _run_obabel([
                        babel["executable"], "-isdf", str(sdf_path),
                        f"-o{fmt}", "-O", str(converted),
                    ], expected_output=converted)
                    if not ok:
                        return _result("BLOCKED", "OPENBABEL_CONVERSION_FAILED", detail)
                    artifacts.append({"path": str(converted), "format": fmt, "sha256": _sha(converted.read_bytes()), "size_bytes": converted.stat().st_size})
                outputs_complete = True
            except OSError as exc:
                return _result("FAILED", "CONFORMER_OUTPUT_WRITE_FAILED", f"Could not write conformer output: {exc}")
            finally:
                # Output is an all-or-nothing operation. Remove only paths
                # that this invocation was about to create if any stage fails.
                if not outputs_complete:
                    for created_path in created_paths:
                        try:
                            created_path.unlink(missing_ok=True)
                        except OSError:
                            pass

        return {
            "schema_version": _RESULT_SCHEMA,
            "operation_id": _OPERATION_ID,
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "molecular_identity": {
                "input_format": source["format"],
                "canonical_isomeric_smiles": canonical_smiles,
                "formula": rdMolDescriptors.CalcMolFormula(molecule),
                "atom_count_including_hydrogen": molecule.GetNumAtoms(),
                "heavy_atom_count": molecule.GetNumHeavyAtoms(),
                "source_path": source.get("source_path"),
                "source_sha256": source["sha256"],
            },
            "charge": {
                "formal_charge": formal_charge, "declared_charge": cfg["charge"],
                "status": "PASS", "source": "RDKit molecular graph after optional Open Babel preprocessing",
            },
            "spin": {
                "electron_count": electron_count, "multiplicity": multiplicity,
                "inferred_minimum_multiplicity": inferred_multiplicity,
                "declared_multiplicity": cfg["multiplicity"],
                "parity_validation": "PASS",
                "inference_basis": "total electron-count parity only; not a spectroscopic spin-state assignment",
            },
            "force_field": cfg["force_field"],
            "generation": {
                "method": "RDKit ETKDGv3", "random_seed_base": cfg["seed"],
                "random_seeds": seeds, "n_conformers_requested": cfg["n"],
                "n_conformers_embedded": cfg["n"] - len(embed_failures),
                "n_conformers_optimized_and_validated": len(rows),
                "n_conformers_after_rmsd_deduplication": len(unique),
                "embedding_failed_seeds": embed_failures,
                "optimization_or_validation_failed_seeds": optimize_failures,
                "duplicate_conformers": duplicates,
                "rmsd_threshold_angstrom": cfg["rmsd"],
            },
            "lowest_energy_conformer": top[0],
            "top_k_conformers": top,
            "validation": {
                "status": "PASS", "charge": "PASS", "spin_multiplicity_parity": "PASS",
                "bond_lengths": "PASS", "stereochemistry": "PASS",
                "coordinates_finite": "PASS", "non_periodic": "PASS",
            },
            "preprocessing": {
                "openbabel_used": bool(babel["requested"]),
                "ph_preprocessing_requested": bool(babel["ph_requested"]),
                "ph": babel["ph"],
                "processed_sdf_sha256": processed_sha,
                "openbabel_diagnostic": babel_diagnostic or None,
                "output_conversion": babel["output_format"],
            },
            "artifacts": artifacts,
            "provenance": {
                "rdkit_version": rdBase.rdkitVersion,
                "force_field": cfg["force_field"], "random_seed_base": cfg["seed"],
                "seed_derivation": "base_seed + conformer_index modulo RDKit signed 32-bit seed range",
                "max_iterations": cfg["iterations"],
                "openbabel_executable": babel["executable"] if babel["requested"] else None,
                "openbabel_processed_sdf_sha256": processed_sha,
                "output_sha256s": [item["sha256"] for item in artifacts],
            },
            "compatible_calculation_engines": list(_ENGINES),
            "scientific_boundary": {
                "scientific_approval": False, "production_ready": False,
                "energy_semantics": "MMFF94s/UFF molecular-mechanics energy in kcal/mol, not a production ORCA, CP2K or LAMMPS energy.",
                "spin_semantics": "electron-count parity is checked; actual spin-state selection remains an explicit downstream Owner/method input.",
            },
        }


__all__ = ["build_molecular_conformer"]
