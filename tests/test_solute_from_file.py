#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""A solute read from a PDB file, solvated in a periodic box from its dimensions
(SEAMM job 599, 2026-12-14: chymotrypsin in water with Cl-).

The solute was far from the origin and had no formal charges, unlike the water and
ions from SMILES. Packmol's "center" moved it to the origin before the shift in
"fixed", which was meant for the uncentered solute, so it landed outside the cell
and the water overlapped it; and the formal charges came out short of the atoms.
"""

import json
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pytest
import seamm

from molsystem import SystemDB
import packmol_step
from packmol_step.packmol import atom_columns, set_atom_columns

test_dir = Path(__file__).resolve().parent

THICKNESS = 10.0
# Where the solute is in its file, far from the origin like a protein from the PDB
OFFSET = np.array([40.0, -20.0, 60.0])


def packmol_executable():
    path = shutil.which("packmol")
    if path is None:
        candidate = Path.home() / "miniconda3/envs/seamm-packmol/bin/packmol"
        if candidate.exists():
            path = str(candidate)
    return path


@pytest.fixture()
def solvated(tmp_path):
    """get_input for a solute read from a PDB file, in water with Cl-."""
    seamm.flowchart_variables = seamm.Variables()
    system_db = SystemDB(filename="file:pdb_solute_db?mode=memory&cache=shared")
    tmp_db = SystemDB(filename="file:pdb_solute_tmp_db?mode=memory&cache=shared")
    try:
        # Write a PDB file of a dipeptide away from the origin, and read it back
        scratch = system_db.create_system(name="scratch")
        configuration = scratch.create_configuration(name="from SMILES")
        configuration.from_smiles("CC(=O)NC(C)C(=O)NC", flavor="openbabel")
        xyz = np.array(configuration.atoms.get_coordinates()) + OFFSET
        configuration.atoms.set_coordinates(xyz.tolist())
        path = tmp_path / "solute.pdb"
        path.write_text(configuration.to_pdb_text())

        system = system_db.create_system(name="solute")
        solute = system.create_configuration(name="from file")
        solute.from_pdb_text(path.read_text())
        assert "formal_charge" not in solute.atoms

        data = json.loads(
            (test_dir / "inputs" / "test_1_spherical_region.json").read_text()
        )
        data["molecules"]["value"] = [
            {
                "component": "solute",
                "source": "configuration",
                "definition": "solute/from file",
                "count": "1",
            },
            {
                "component": "fluid",
                "source": "SMILES",
                "definition": "O",
                "count": "1",
                "measure": "proportion",
            },
            {
                "component": "fluid",
                "source": "SMILES",
                "definition": "[Cl-]",
                "count": "1.0",
                "measure": "molarity (mol/L)",
            },
        ]
        for key, value, units in (
            ("periodic", "Yes", None),
            ("shape", "rectangular", None),
            ("dimensions", "calculated from the solute dimensions", None),
            ("fluid amount", "using the density", None),
            ("density", "1.0", "g/ml"),
            ("solvent thickness", str(THICKNESS), "Å"),
        ):
            data[key] = {"value": value, "units": units}
        parameters = packmol_step.PackmolParameters()
        parameters.from_dict(data)
        P = parameters.current_values_to_dict(context=seamm.flowchart_variables._data)

        molecules, files, text, cell = packmol_step.Packmol.get_input(
            P, system_db, tmp_db, seamm.flowchart_variables
        )
        solute_xyz = np.array(solute.atoms.get_coordinates(fractionals=False))
        yield {
            "molecules": molecules,
            "files": files,
            "cell": np.array(cell),
            "solute_xyz": solute_xyz,
            "system_db": system_db,
        }
    finally:
        system_db.close()
        tmp_db.close()


def fixed_shift(input_text):
    """The solute's "fixed" shift, checking that it is not also centered."""
    lines = input_text.splitlines()
    start = lines.index("structure input_1.pdb")
    end = lines.index("end structure", start)
    block = [line.strip() for line in lines[start:end]]
    assert "center" not in block
    (fixed,) = [line for line in block if line.startswith("fixed")]
    return np.array([float(x) for x in fixed.split()[1:4]])


@pytest.mark.unit
def test_solute_is_placed_in_the_cell(solvated):
    """The shift puts the solute's bounding box in the middle of the cell, half the
    solvent thickness from each face."""
    cell = solvated["cell"]
    xyz = solvated["solute_xyz"]
    sides = xyz.max(axis=0) - xyz.min(axis=0)
    assert cell == pytest.approx(sides + THICKNESS, abs=1.0e-3)

    placed = xyz + fixed_shift(solvated["files"]["input.inp"])
    assert placed.min(axis=0) == pytest.approx([THICKNESS / 2] * 3, abs=1.0e-3)
    assert placed.max(axis=0) == pytest.approx(cell - THICKNESS / 2, abs=1.0e-3)


@pytest.mark.unit
def test_atom_columns_for_a_solute_without_them(solvated):
    """The solute has no formal charges, the Cl- does: every atom gets one."""
    molecules = solvated["molecules"]
    solute, water, chloride = molecules
    assert chloride["number"] > 0
    n_atoms = sum(m["number"] * m["n_atoms"] for m in molecules)

    columns = atom_columns(molecules)
    q = columns["formal_charge"]
    assert len(q) == n_atoms
    n_solute = solute["n_atoms"]
    n_water = water["number"] * water["n_atoms"]
    assert q[:n_solute] == [0] * n_solute
    assert q[-chloride["number"] :] == [-1] * chloride["number"]
    assert sum(q) == -chloride["number"]
    assert all(x == 0 for x in q[n_solute : n_solute + n_water])


@pytest.mark.skipif(packmol_executable() is None, reason="PACKMOL is not installed")
def test_packed_solute_and_fluid(solvated, tmp_path):
    """Run Packmol: the solute ends inside the cell, the fluid does not overlap it
    or its periodic images, and the atom data fills the packed configuration."""
    molecules = solvated["molecules"]
    cell = solvated["cell"]
    work = tmp_path / "packmol"
    work.mkdir()
    for name, contents in solvated["files"].items():
        (work / name).write_text(contents)
    with open(work / "input.inp") as fd:
        subprocess.run(
            [packmol_executable()],
            stdin=fd,
            cwd=work,
            capture_output=True,
            check=True,
        )
    pdb = (work / "packmol.pdb").read_text()

    xyz = []
    for line in pdb.splitlines():
        if line.startswith(("ATOM", "HETATM")):
            xyz.append([float(line[30:38]), float(line[38:46]), float(line[46:54])])
    xyz = np.array(xyz)
    n_atoms = sum(m["number"] * m["n_atoms"] for m in molecules)
    assert len(xyz) == n_atoms

    n_solute = molecules[0]["n_atoms"]
    solute = xyz[:n_solute]
    fluid = xyz[n_solute:]
    # The PDB file has three decimals
    assert solute.min(axis=0) == pytest.approx([THICKNESS / 2] * 3, abs=2.0e-3)
    assert solute.max(axis=0) == pytest.approx(cell - THICKNESS / 2, abs=2.0e-3)
    assert (fluid >= 0).all() and (fluid <= cell).all()

    d = fluid[:, None, :] - solute[None, :, :]
    d -= cell * np.round(d / cell)
    r = np.sqrt((d**2).sum(axis=-1))
    assert r.min() > 1.5

    # The step's own assembly of the packed configuration
    system = solvated["system_db"].create_system(name="packed")
    configuration = system.create_configuration(name="packed")
    configuration.from_pdb_text(pdb)
    set_atom_columns(configuration, atom_columns(molecules))
    q = configuration.atoms.get_column_data("formal_charge")
    assert len(q) == n_atoms
    assert sum(q) == -molecules[2]["number"]
