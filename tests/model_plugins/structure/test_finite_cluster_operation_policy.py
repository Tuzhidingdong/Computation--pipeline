from pathlib import Path
import tempfile
import numpy as np
from ase.io import read
from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster

def test_ase_builder_applies_padding_on_both_faces_of_every_axis():
 with tempfile.TemporaryDirectory() as temp:
  output=Path(temp)/"cluster.extxyz"
  result=build_finite_metal_cluster({"shape":"icosahedron","element":"Cu","number_of_shells":2,
   "lattice_constant_angstrom":3.615,"vacuum_padding_per_side_angstrom":15.0},output_path=output)
  assert result["status"]=="STRUCTURE_BUILT_FOR_REVIEW",result
  atoms=read(str(output),format="extxyz")
  pos=atoms.get_positions()
  cell=np.asarray(atoms.cell.array)
  for axis in range(3):
   extent=float(pos[:,axis].max()-pos[:,axis].min())
   assert abs(float(pos[:,axis].min())-15.0)<1e-7
   assert abs(float(cell[axis,axis])-extent-30.0)<1e-7
  assert atoms.pbc.tolist()==[False,False,False]
  assert result["structure"]["metadata"]["vacuum_padding_per_side_angstrom"]==15.0


def test_versioned_default_materializes_for_non_cu_decahedron():
 from pipeline_contracts.model_plugins.structure.operation_policy import materialize_operation_parameters
 materialized=materialize_operation_parameters(
  "build_finite_metal_cluster",
  {"shape":"decahedron","element":"Ni","p":2,"q":2,"r":0,"lattice_constant_angstrom":3.52},
  {})
 assert materialized["status"]=="READY"
 assert materialized["parameters"]["vacuum_padding_per_side_angstrom"]==15.0
 assert materialized["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]["source_kind"]=="OPERATION_DEFAULT"
 with tempfile.TemporaryDirectory() as temp:
  output=Path(temp)/"ni_decahedron.extxyz"
  result=build_finite_metal_cluster(materialized["parameters"],output_path=output)
  assert result["status"]=="STRUCTURE_BUILT_FOR_REVIEW",result
  atoms=read(str(output),format="extxyz")
  assert len(atoms)>0
  assert set(atoms.get_chemical_symbols())=={"Ni"}
  pos=atoms.get_positions()
  cell=np.asarray(atoms.cell.array)
  for axis in range(3):
   extent=float(pos[:,axis].max()-pos[:,axis].min())
   assert abs(float(pos[:,axis].min())-15.0)<1e-7
   assert abs(float(cell[axis,axis])-extent-30.0)<1e-7
  assert atoms.pbc.tolist()==[False,False,False]
