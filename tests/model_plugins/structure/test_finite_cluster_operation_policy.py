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
