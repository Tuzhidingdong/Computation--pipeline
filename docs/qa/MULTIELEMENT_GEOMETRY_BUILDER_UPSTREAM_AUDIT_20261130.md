# Upstream audit: multi-element geometry builders and structure algorithms

**Audit date:** 2026-11-30  
**Scope:** Lane D of [Computation--pipeline#42](https://github.com/Tuzhidingdong/Computation--pipeline/issues/42)  
**Baseline:** PR #37 exact HEAD `8b37fa336ae5aa2a056fe1dc2291ea1a467c7c1c`  
**Change type:** docs-only research. No dependencies installed; no production code, tests, PR #32, PR #37, or main branch changed.

## 1. Executive conclusion

There is no single reviewed upstream package that can infer a scientifically valid finite multi-element nanoparticle from a chemical formula alone. A usable pipeline must receive an explicit structural model definition: crystal prototype or other seed specification, lattice and basis, particle shape/size, composition, eligible/fixed sites, and any surface/interface assumptions that affect the model.

The best-supported composable approach is:

1. **Geometry seed:** use WulffPack `SingleCrystal` when the user has selected a crystalline prototype and supplied surface energies/facets; use ASE cluster builders for supported discrete shapes and layer-built cubic particles. WulffPack accepts an ASE `Atoms` primitive structure and its atomistic output is also an ASE `Atoms` object. Its implementation repeats the standardized primitive structure and removes atoms outside facets, so a multi-species ordered basis is a plausible supported input. However, the official examples demonstrate single-element primitive structures, not a binary/multicomponent basis. Therefore multi-species basis preservation must be demonstrated by a pinned-version acceptance test before registering this as a general multi-element capability. The requested atom count is approximate, not exact.
2. **Composition/occupancy ordering:** use ACAT's `SymmetricClusterOrderingGenerator` or `RandomOrderingGenerator` on the already-existing ASE nanoparticle/surface template. ACAT is not the seed geometry generator. Its API explicitly requires a nanoparticle or surface `ase.Atoms` template. Its composition input is concentrations, so exact integer counts must be checked after generation.
3. **Periodic alloy ordering:** use icet for derivative-structure enumeration or special quasirandom structures (SQS) when the task is based on an already-defined periodic prototype/cluster space. It is not a free-standing nanoparticle builder.
4. **Substitution/doping and crystal transformations:** use pymatgen transformations only when the input periodic structure, species/oxidation-state rules, charge policy, and allowed sites are explicit. These APIs do not create a finite cluster shape from a formula.
5. **Workflow orchestration:** atomate2 can orchestrate calculation workflows and retain job/runtime records, but it is not a geometry builder. Energies or relaxations exist only when a real supported calculator/code workflow is configured and executed.
6. **Validation and artifact registration:** the Pipeline must validate exact composition, permitted site changes, atom identity mapping, geometry/cell/PBC invariants, output read-back, uniqueness, and provenance before creating a candidate Artifact. A candidate must not become approved automatically.

**Recommended direction:** implement no bespoke scientific algorithm in this lane. Treat WulffPack/ASE as candidate geometry providers and ACAT/icet/pymatgen as distinct operation providers behind capability declarations. Do not represent them as interchangeable “multi-element builders”.

## 2. Review method and evidence limits

The review used official project documentation, API reference/source pages, release metadata, and PyPI package metadata available on 2026-11-30. Versions below are the latest release versions identified on that date, not a dependency recommendation or proof of compatibility with this repository's runtime.

No packages were installed or executed. In particular, this report does **not** claim a successful binary/multicomponent WulffPack integration test, a successful cross-version compatibility test, any geometry relaxation, or any energy calculation. The report distinguishes documented API behaviour from conclusions that still require a Pipeline acceptance test.

PyPI provenance metadata is not present for some inspected release artifacts (including ACAT 2.0.3 and WulffPack 1.5). This is a supply-chain verification item, not evidence that those artifacts are unsafe. An eventual dependency decision should pin exact artifacts and verify source/release correspondence and hashes.

## 3. Candidate comparison

| Project / inspected release | License and runtime metadata | Seed geometry | Composition / ordering | Transform / relax / energy | Assessment |
|---|---|---|---|---|---|
| [WulffPack 1.5](https://pypi.org/project/wulffpack/1.5/) | MPL-2.0; Python >=3.9; ASE, spglib, NumPy, SciPy, Matplotlib; latest release 2025-07-30; PyPI marks Production/Stable and lists two maintainers | **Yes:** atomistic Wulff, decahedral, icosahedral and Winterbottom shapes from explicit crystal structure and surface/interface parameters | It carries the primitive-cell basis into the atomistic construction; does not choose alloy occupancy/segregation | No calculator or relaxation/energy solver bundled | **Best geometry-builder candidate** for explicit crystalline prototypes. Multi-species basis behavior needs a focused regression before general capability registration; release cadence/compatibility need checking. |
| [ASE 3.30.0](https://pypi.org/project/ase/3.30.0/) | LGPL-2.1-or-later; Python >=3.11; NumPy, SciPy, Matplotlib; spglib optional for some symmetry features; released 2026-11-27; Mature classifier | **Yes, shape-specific:** Icosahedron, Decahedron, Octahedron and layer/surface builders; cubic layer factories support compound symbol tuples | Some ordered compounds/shapes are expressible; Octahedron has a narrow `alloy=True` mode; not a general arbitrary multicomponent site-occupancy enumerator | ASE supplies calculator interfaces and optimization utilities, but results require an attached calculator | **Core structure container and practical builder**, especially for supported cubic/layer shapes. Do not claim every shape/prototype or arbitrary alloy is supported. |
| [ACAT 2.0.3](https://pypi.org/project/acat/2.0.3/) | LGPLv3; Python >=3.6; NetworkX >=2.4, ASE; ASAP3 strongly recommended but not required and does not support Windows; released 2026-04-12 | **No:** requires an existing ASE nanoparticle/surface template | **Yes:** random and symmetry-constrained chemical orderings for multi-component alloy templates | Adsorbate decoration and catalyst-surface utilities; no general geometry relaxation/energy solver | **Use only as an ordering/decorating capability**, never label it a seed geometry generator. |
| [icet 4.0](https://pypi.org/project/icet/4.0/) | MPL-2.0; Python >=3.10; ASE, NumPy, SciPy, pandas, numba, spglib, trainstation; pip build requires C++17 compiler; released 2026-09-05; Production/Stable | **No:** requires a primitive/reference structure or ClusterSpace | **Yes:** derivative-structure enumeration and SQS for periodic alloys, with concentration restrictions | Cluster expansion can model/sample energies only after training data and a fitted model are supplied; no ab initio calculator is implied | **Strong periodic-alloy operation**, not a finite particle geometry builder. |
| [pymatgen 2026.10.24](https://pypi.org/project/pymatgen/2026.10.24/) | MIT; Python >=3.12; uses pymatgen-core and supporting scientific packages; release 2026-10-23 | **No general finite cluster builder:** `Structure` needs lattice/sites; `Molecule` needs explicit species/coordinates | **Yes, on existing structures:** disordered-site ordering and explicit substitution/doping transformations | Some transformations can return computed/ranked energies only when their implementation has the required energy model; not a general relaxation engine | **Useful transformation layer** for periodic crystals and explicit chemistry rules; not a substitute for seed geometry generation. |
| [atomate2 0.1.7](https://pypi.org/project/atomate2/0.1.7/) | BSD-3-Clause-LBNL; Python >=3.12; built on pymatgen, custodian, jobflow and code-specific integrations; released 2026-10-29; Production/Stable | **No:** workflow accepts structures as calculation inputs | Does not provide general atom-site occupancy generation as its primary role | **Workflow orchestration:** can run relaxations/properties through configured VASP/other supported backends; actual computation depends on installed/configured code and calculator | **Do not put in the geometry-builder slot.** Consider only as an orchestration layer if a future workflow specifically needs its calculation/job model. |
| [CatKit 0.5.0 docs](https://catkit.readthedocs.io/en/latest/) / [repository](https://github.com/SUNCAT-Center/CatKit) | GPL-3.0; docs identify 0.5.0 (2018); repository activity page reports last update 2025-05-20 | Surface/slab builder, not a general finite 3D nanoparticle seed builder | Catalysis-specific structure/site utilities; not a replacement for ACAT's nanoalloy ordering API | Surface adsorption/catalysis utilities; external calculators needed for energies | **Not recommended for this capability.** Older documented release and GPL-3.0 require an explicit maintenance/runtime and license review before any adoption. |
| [AtomicStructureGenerator](https://github.com/SUNCAT-Center/AtomicStructureGenerator) | Repository reports last update 2019-02-07; no clearly identified root license was established in this audit | Uses a crystal-structure prototype database to generate bulk crystal structures, not nanoparticle clusters | Prototype/system enumeration, not cluster site ordering | No demonstrated relaxation/energy engine | **Do not adopt** without license clarification and a fresh maintenance/API review; not a finite cluster builder. |

## 4. API-level findings

### 4.1 WulffPack — strongest candidate for a crystalline atomistic seed

Public API:

~~~python
from wulffpack import SingleCrystal

particle = SingleCrystal(
    surface_energies={(1, 1, 0): 1.0, (1, 0, 0): 1.08},
    primitive_structure=primitive_atoms,  # ASE Atoms primitive cell
    natoms=1000,                         # approximate target
)
seed_atoms = particle.atoms              # ASE Atoms, non-periodic particle
~~~

The public constructor is `SingleCrystal(surface_energies, primitive_structure=None, natoms=1000, symprec=1e-5, tol=1e-5, symmetry_operations=None)`. The primitive structure defines the point group and the atomic basis; `natoms` sets the particle volume so the number of returned atoms is as close as possible to the target, not guaranteed to be exact. The `atoms` property returns an ASE Atoms object.

The official implementation passes a standardized ASE Atoms primitive structure into the base particle and creates a repeated copy of that structure before clipping atoms outside the facets. This means the basis species are carried by the atomistic tiling path. It is stronger evidence than a purely continuum Wulff-shape API, but still does not replace an explicit acceptance test for mixed-species primitive cells: standardization, basis identities, and returned species counts must be checked at the pinned WulffPack/spglib/ASE versions.

Important boundaries:

- Input surface energies are supplied by the caller; WulffPack does not calculate them or determine which crystal prototype is scientifically correct.
- Facet inputs are Miller-index-to-scalar-energy mappings. They do not model arbitrary termination-dependent or local-composition-dependent surface energies/segregation. A multi-element alloy with different facet terminations may require a richer physical model than one scalar per Miller plane.
- It does not optimize atomic coordinates or calculate energies. It produces a geometrical seed.
- Decahedron/icosahedron variants have additional symmetry/twin assumptions; do not treat them as unconstrained shape generators.
- The standard Wulff shape can use arbitrary crystal symmetry according to the docs; the decahedron implementation has a cubic-symmetry requirement.

Official evidence:
- [SingleCrystal API](https://wulffpack.materialsmodeling.org/moduleref/single_crystal.html)
- [Basic usage and arbitrary-crystal example](https://wulffpack.materialsmodeling.org/tutorials/basic_usage.html)
- [SingleCrystal source](https://wulffpack.materialsmodeling.org/_modules/wulffpack/single_crystal.html)
- [BaseParticle source; primitive structure is repeated to build the atomistic output](https://wulffpack.materialsmodeling.org/_modules/wulffpack/core/base_particle.html)
- [PyPI 1.5 metadata and dependencies](https://pypi.org/project/wulffpack/1.5/)

### 4.2 ASE — mature generic container plus explicit shape builders

ASE returns the common `ase.Atoms` model used by WulffPack, ACAT and icet. Relevant documented APIs include:

~~~python
from ase.cluster import Icosahedron, Octahedron
from ase.cluster.cubic import FaceCenteredCubic

ico = Icosahedron('Ni', noshells=4)
octa = Octahedron('Ni', length=7, cutoff=2)
fcc_particle = FaceCenteredCubic(
    'Cu',
    surfaces=[(1, 0, 0), (1, 1, 0), (1, 1, 1)],
    layers=[6, 9, 5],
    latticeconstant=3.61,
)
~~~

The `ase.cluster` constructors are useful when their crystal/shape assumptions match the selected model. The documented cubic layer builders take a string or a tuple of strings for compounds. ASE documents three cubic nanoparticle factory families as currently working: FaceCenteredCubic, BodyCenteredCubic and SimpleCubic; other listed structure modules are explicitly marked as not yet working correctly in the cluster documentation. Its `wulff_construction` documentation also warns that the construction currently works only with cubic lattices.

ASE's `Octahedron` exposes `alloy=False`; the alloy mode is a narrow ordered-alloy construction, not a universal arbitrary-composition generator. The `Icosahedron` and `Decahedron` constructors use a single element symbol. Therefore the correct description is “shape-specific seed construction with limited compound support”, not “unrestricted multi-element nanoparticle builder”.

Official evidence:
- [Nanoparticle and cluster documentation](https://docs.ase-lib.org/ase/cluster/cluster.html)
- [ASE 3.30.0 release metadata](https://pypi.org/project/ase/3.30.0/)
- [ASE installation requirements](https://ase.gitlab.io/ase/install.html)

### 4.3 ACAT — occupancy/order generation on an existing seed

Public APIs:

~~~python
from acat.build.ordering import (
    RandomOrderingGenerator,
    SymmetricClusterOrderingGenerator,
)

random_generator = RandomOrderingGenerator(
    atoms=seed_atoms,                 # existing ASE nanoparticle/slab
    elements=['Ni', 'Cu', 'Pt', 'Au'],
    composition={'Ni': 0.4, 'Cu': 0.3, 'Pt': 0.2, 'Au': 0.1},
)
random_generator.run(num_gen=50, unique=True)

symmetric_generator = SymmetricClusterOrderingGenerator(
    atoms=seed_atoms,                 # existing ASE nanoparticle
    elements=['Ni', 'Cu', 'Pt', 'Au'],
    symmetry='spherical',
    composition={'Ni': 0.4, 'Cu': 0.3, 'Pt': 0.2, 'Au': 0.1},
)
symmetric_generator.run(max_gen=50, mode='stochastic', verbose=True)
~~~

The API docs explicitly define `atoms` as an existing nanoparticle or surface template, accept an ASE Atoms object, and describe output as chemical orderings. The symmetric generator supports user-defined equivalence groups and saves generated structures as an ASE trajectory. The random generator supports random alloy orderings for bulk, slab or nanoparticle templates; `unique=True` filters duplicate patterns using graph automorphism-based identity checks.

Important boundaries:

- Geometry and site count come from the supplied template. ACAT does not infer a shape, lattice or cluster size from a formula.
- The `composition` argument is a concentration dictionary. Convert the scientific target into exact integer counts using the actual number of eligible sites, then verify the returned symbols/counts exactly. Fractions alone are not an exact-count contract.
- If only a subset of sites is allowed to change, pass/maintain the exact allowed site groups through an adapter and verify all fixed sites after read-back. Do not assume a generic ordering API enforces Pipeline-specific fixed-site policy.
- ACAT's published page recommends ASAP3 but says it is not required; ASAP3 does not support Windows. Do not make it a mandatory dependency without a concrete measured need.
- ACAT's package notes that several light elements are treated as adsorbates by default in its catalysis-oriented site logic. This must be considered before using adsorption/site helpers outside ordinary metal nanoalloys.
- The docs do not advertise a random seed argument for these generator constructors/run signatures. Do not promise deterministic replay unless a pinned release's actual RNG control is demonstrated; always persist the exact output artifact hash and runtime receipt.

Official evidence:
- [ACAT 2.0.3 build/order API](https://asm-dtu.gitlab.io/acat/build.html)
- [ACAT PyPI package, dependencies, platform note and license](https://pypi.org/project/acat/2.0.3/)

### 4.4 icet — periodic alloy enumeration and SQS

The relevant public tools are:

~~~python
from icet.tools import enumerate_structures
structures = enumerate_structures(
    structure=primitive_atoms,
    sizes=supercell_sizes,
    chemical_symbols=allowed_symbols,
    concentration_restrictions=restrictions,
)

from icet.tools.structure_generation import generate_sqs
sqs = generate_sqs(
    cluster_space=cluster_space,
    max_size=max_size,
    target_concentrations=target_concentrations,
)
~~~

`enumerate_structures` takes an ASE Atoms primitive structure and yields inequivalent derivative structures on the specified lattice, with allowed species and concentration restrictions. The docs explicitly note boundary-condition sensitivity and show surface enumeration with `pbc=[True, True, False]`. `generate_sqs` takes an already-built ClusterSpace and target sublattice concentrations.

This is suitable for periodic alloy enumeration/SQS, and potentially a defined periodic slab enumeration task. It does not construct an unconstrained finite nanoparticle geometry from zero. A cluster-expansion model/energy ranking is separate: meaningful energy predictions require training structures/data and a fitted model. Pip installation also requires a C++17 compiler; Conda packages are an alternative. Do not silently add its compiler or numeric stack to a production environment.

Official evidence:
- [icet tools API](https://icet.materialsmodeling.org/moduleref/tools.html)
- [icet installation requirements](https://icet.materialsmodeling.org/get_started/installation.html)
- [icet 4.0 release/license/runtime metadata](https://pypi.org/project/icet/4.0/)

### 4.5 pymatgen — explicit transformations of existing periodic structures

Relevant APIs include:

~~~python
from pymatgen.transformations.standard_transformations import (
    SubstitutionTransformation,
    DopingTransformation,
    EnumerateStructureTransformation,
)

substituted = SubstitutionTransformation(
    {'Li': 'Na'}
).apply_transformation(existing_structure)

doped = DopingTransformation(
    dopant=explicit_dopant_species_with_oxidation_state
).apply_transformation(existing_structure)

ordered = EnumerateStructureTransformation(
    min_cell_size=1,
    max_cell_size=4,
).apply_transformation(disordered_structure, return_ranked_list=20)
~~~

These transformations begin with an existing pymatgen Structure. The doping API requires a dopant Species with oxidation state and uses ionic-radius/charge-compensation logic; the caller still has to provide the scientific charge policy and validate whether suggested sites are allowed. The enumlib-backed ordering transformation depends on external enumlib executables (the installation docs describe the enumlib requirement/alternative). Pymatgen also contains slab transformations from bulk structures, but that does not make it a general finite nanoparticle builder.

The current 2026.10.24 package release requires a separate pymatgen-core package and the current project runtime metadata requires Python 3.12 or later. This is an explicit environment compatibility gate, not a reason to raise the Pipeline's Python floor.

Official evidence:
- [Transformation API](https://pymatgen.org/pymatgen.transformations.html)
- [Installation and enumlib requirements](https://pymatgen.org/installation.html)
- [2026.10.24 changelog](https://pymatgen.org/CHANGES.html)
- [pymatgen releases](https://github.com/materialsproject/pymatgen/releases)
- [pymatgen 2026.10.24 PyPI metadata](https://pypi.org/project/pymatgen/2026.10.24/)

### 4.6 atomate2 — calculation workflow orchestration, not structure construction

Atomate2's documented API composes calculation flows using Maker objects and jobflow. Its published examples pass an already constructed pymatgen Structure into a workflow maker; a relaxation is a configured calculation step, not a geometry-generation algorithm. Its workflows depend on code-specific integrations (for example VASP) and the actual executable/calculator configuration.

It can be considered later for calculation workflow orchestration and job metadata, but it should not be registered as a geometry seed generator, ordering engine, or proof that an energy/relaxation has been computed. The package's current runtime metadata requires Python >=3.12 and its dependencies are materially heavier than a small structure-only adapter.

Official evidence:
- [atomate2 0.1.7 package description, workflow composition and example](https://pypi.org/project/atomate2/0.1.7/)
- [atomate2 documentation](https://materialsproject.github.io/atomate2/)

### 4.7 CatKit and AtomicStructureGenerator — adjacent but not suitable for the target slot

CatKit's `catkit.build.surface(elements, size, miller, termination, fixed, vacuum, ...)` returns a surface slab from a bulk input. Its documentation is explicitly versioned 0.5.0 and its repository is GPL-3.0. That is useful for a future surface-slab operation, but not a general finite cluster builder. Its license and older release/docs warrant review before any dependency adoption.

AtomicStructureGenerator describes itself as generating crystal structures for a system from the Crystal Structure Prototype Database. That is a bulk-prototype search direction, not a finite nanoparticle seed generator. The repository last-update information found in this audit is 2019-02-07, and a clear root license was not established. Exclude it from dependency adoption pending a license and maintenance investigation.

Official evidence:
- [CatKit build.surface API](https://catkit.readthedocs.io/en/latest/modules/catkit.html)
- [CatKit repository, GPL-3.0 and scope](https://github.com/SUNCAT-Center/CatKit)
- [SUNCAT-Center repository activity](https://github.com/orgs/SUNCAT-Center/repositories)
- [AtomicStructureGenerator repository](https://github.com/SUNCAT-Center/AtomicStructureGenerator)

## 5. Operation fit: keep these capabilities separate

| Pipeline operation | Best-fit upstream candidate | Input that must already exist | What the operation may claim |
|---|---|---|---|
| Crystalline cluster seed geometry | WulffPack SingleCrystal; ASE shape/layer builders as alternatives | Explicit crystal prototype/lattice/basis; selected shape; surface/facet energies or discrete dimensions/layers | A geometrical ASE Atoms seed was generated under the supplied shape rules |
| Composition / occupancy ordering on cluster | ACAT SymmetricClusterOrderingGenerator or RandomOrderingGenerator | SHA-verified ASE Atoms seed; eligible sites; allowed species; exact target counts or fractions | A set of composition/order candidates was generated on the same seed |
| Periodic alloy ordering / SQS | icet; pymatgen enumlib ordering where appropriate | Primitive/reference crystal structure; allowed sublattices; concentration restrictions | Periodic derivative structures or an SQS candidate set was generated |
| Substitution / doping | pymatgen transformations or a narrowly scoped Pipeline adapter | Existing structure; explicit substitution map or dopant oxidation state; charge/site policy | A constrained transformation candidate was produced |
| Slab / surface transformation | ASE or CatKit/pymatgen slab functionality | Explicit bulk/prototype; Miller indices; termination and vacuum/fixed-layer policy | A slab candidate was constructed |
| Geometry optimization / energy evaluation | ASE calculator interface / atomate2 code-specific workflows / actual configured potential or DFT engine | A structure plus an identified and compatible calculator, settings, executable and run environment | Only the completed calculator's actual results, with input/output evidence |
| Adsorbate decoration | ACAT adsorption utilities or explicitly selected builder | Existing slab/cluster; surface/site definition; adsorbate geometry/orientation/constraints | Adsorbate-decorated structure candidate |

The operation registry should therefore use distinct operation identifiers, not a generic `multielement_builder` flag. ACAT ordering cannot satisfy a missing geometry-generation operation. WulffPack cannot satisfy an alloy occupancy search. A periodic SQS tool cannot be used to infer a nanoparticle morphology.

## 6. Proposed composable execution pattern (no implementation in this lane)

~~~text
Explicit ModelRecipe + source evidence
             |
             v
Validate structural inputs and unresolved scientific choices
             |
             v
Geometry seed provider
  - WulffPack OR ASE shape/layer builder
             |
             v
Read-back seed Artifact + SHA + atom/basis identity map
             |
             v
Optional ordering provider
  - ACAT for finite cluster/slab
  - icet for periodic alloy / SQS
  - pymatgen for explicit substitution/doping
             |
             v
Candidate Artifact(s) + exact composition/site map
             |
             v
Independent structure validator
  - exact integer composition
  - eligible/fixed site constraints
  - atom identity mapping
  - geometry/cell/PBC invariants
  - read-back and SHA
  - duplicate policy / search cap
             |
             v
Human Review / Approval gate
             |
             v
Approved/frozen model only after explicit approval
~~~

An operation recipe should record at minimum:

- operation ID and capability/provider ID, exact package version and adapter version;
- input Artifact IDs and SHAs, with the seed SHA retained for every ordering child;
- model target and structural role;
- crystal prototype/source, lattice/basis, shape parameters, facet indices and surface-energy source;
- allowed species, exact integer counts, eligible and fixed site indices, and index-to-atom identity mapping;
- parameter values and provenance (user, cited source, derived value, or tool default);
- RNG/seed controls when supported; if the upstream API does not expose reproducible RNG control, record that limitation and the exact produced output SHA;
- output format, output Artifact ID/SHA, read-back summary, validator results and failure codes;
- status transitions. A successful Builder call only produces a candidate; it cannot create an approval event.

Do not infer crystal structure, lattice, particle morphology, oxidation states, surface energies, charge/spin, site groups, supported substrate, or adsorption configuration from a chemical formula alone. If multiple scientifically distinct prototypes, morphologies, terminations or charge policies remain plausible, the Planner must expose alternatives with their evidence and block execution pending the required scientific decision.

## 7. Required adapter acceptance evidence before enabling these tools

These are proposed tests for a later implementation lane. They were **not** executed as part of this docs-only audit.

### WulffPack / ASE geometry seed

1. Use a declared, versioned ordered binary primitive ASE Atoms cell (not a formula-only guess); include a test where the primitive basis has more than one species.
2. Generate a small Wulff particle at fixed surface-energy inputs, pinned WulffPack/ASE/spglib versions, fixed tolerances and deterministic input.
3. Re-read the emitted structure and prove species/basis identity, lattice-derived geometry, atom count, and non-periodic boundary conditions. Explicitly record the actual atom count because `natoms` is approximate.
4. Repeat the same input and compare exact output hash or document the source of nondeterminism. Do not silently change surface energies or prototype to force a match.
5. Test incompatible symmetry, missing facet inputs, malformed primitive cells and impossible geometry as explicit blocked/error states.

### ACAT ordering

1. Input only a SHA-verified seed; pass a predeclared set of eligible sites and protected/fixed sites through the adapter.
2. Test exact count vectors whose ratios are not exactly represented by simple decimal fractions; round/allocate counts before invoking ACAT and verify exact counts afterward.
3. Verify total atom count, coordinates, cell and PBC are unchanged by a pure ordering operation; verify fixed-site species and atom identity mapping.
4. Test symmetry group definitions and duplicate removal, candidate caps, empty/no-candidate cases and malformed compositions.
5. Persist the full generated trajectory and its SHA; prove the read-back frames correspond to the emitted candidates. Do not assume deterministic replay absent an API-supported RNG control.

### icet / pymatgen transformations

1. Test periodicity and allowed sublattice definitions explicitly; ensure surface partial PBC is retained only where the selected API supports it.
2. For enumlib paths, fail clearly when external binaries are missing rather than silently falling back to a different search.
3. For doping, validate oxidation state, charge compensation, substitution-site restrictions and exact counts against the ModelRecipe.
4. Keep the result as a candidate until independent validation and approval.

### Runtime and dependency gate

- Run a compatibility matrix on the Pipeline's supported Python version(s) before adding any optional dependency: ASE 3.30.0 requires Python >=3.11; pymatgen 2026.10.24 and atomate2 0.1.7 require Python >=3.12; icet 4.0 requires Python >=3.10 and a C++17 compiler for pip builds; WulffPack 1.5 lists Python >=3.9; ACAT 2.0.3 lists Python >=3.6 but its optional ASAP3 dependency is not Windows-compatible.
- Keep providers optional and isolated. A missing package, incompatible Python version, missing binary or unavailable calculator must produce a structured blocked state with no misleading candidate/energy claim.
- Do not install any of these packages as part of this audit.

## 8. Recommendation for Pipeline registration

1. **First geometry capability to prototype:** WulffPack `SingleCrystal`, with a narrowly defined applicability of “atomistic Wulff seed from an explicit single-crystal ASE primitive structure and supplied surface energies”. Explicitly gate multi-species primitive bases until the test in §7 passes on pinned versions. Treat target atom count as approximate and enforce a separate exact-count policy only if the user's model definition requires one.
2. **ASE fallback/builder family:** register the documented shape/layer constructors as separate shape-specific capabilities (for example FCC layer-cut, BCC layer-cut, icosahedron, octahedron), each with its own supported structure/element/compound scope. Do not advertise one all-purpose ASE geometry algorithm.
3. **Ordering:** keep the PR #32 ACAT adapter under an occupancy-ordering operation, with a required pre-existing seed Artifact and strong post-generation integer-composition/fixed-site validation.
4. **Periodic structures:** add icet as a separate optional periodic alloy enumeration/SQS capability only after environment and external compiler requirements are met. Use pymatgen transformations for explicit substitutions/doping and periodic crystal transforms.
5. **No atomate2/CatKit dependency solely for nanoparticle seed generation.** Their workflow and surface-specific functionality do not close the finite-cluster geometry gap.
6. All providers should return candidates with exact provenance; existing Pipeline Artifact and Review/Approval mechanisms remain authoritative. No second Registry, Artifact Store or approval system should be introduced.

## 9. Official sources and release references

- ASE cluster API: https://docs.ase-lib.org/ase/cluster/cluster.html
- ASE installation: https://ase.gitlab.io/ase/install.html
- ASE 3.30.0 metadata: https://pypi.org/project/ase/3.30.0/
- ACAT build/order API: https://asm-dtu.gitlab.io/acat/build.html
- ACAT 2.0.3 metadata: https://pypi.org/project/acat/2.0.3/
- WulffPack SingleCrystal API: https://wulffpack.materialsmodeling.org/moduleref/single_crystal.html
- WulffPack basic usage: https://wulffpack.materialsmodeling.org/tutorials/basic_usage.html
- WulffPack atomistic construction source: https://wulffpack.materialsmodeling.org/_modules/wulffpack/core/base_particle.html
- WulffPack 1.5 metadata: https://pypi.org/project/wulffpack/1.5/
- icet tools API: https://icet.materialsmodeling.org/moduleref/tools.html
- icet installation: https://icet.materialsmodeling.org/get_started/installation.html
- icet 4.0 metadata: https://pypi.org/project/icet/4.0/
- pymatgen transformations: https://pymatgen.org/pymatgen.transformations.html
- pymatgen installation: https://pymatgen.org/installation.html
- pymatgen change log: https://pymatgen.org/CHANGES.html
- pymatgen 2026.10.24 metadata: https://pypi.org/project/pymatgen/2026.10.24/
- atomate2 0.1.7 metadata and workflow overview: https://pypi.org/project/atomate2/0.1.7/
- atomate2 documentation: https://materialsproject.github.io/atomate2/
- CatKit build.surface API: https://catkit.readthedocs.io/en/latest/modules/catkit.html
- CatKit repository/license: https://github.com/SUNCAT-Center/CatKit
- AtomicStructureGenerator repository: https://github.com/SUNCAT-Center/AtomicStructureGenerator

---

**Audit disposition:** suitable to feed Lane C's Capability/Operation architecture and a future implementation plan. It is not a production integration, does not prove a supported general-purpose multi-element cluster builder, and does not approve any scientific model.
