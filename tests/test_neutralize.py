#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Ions to neutralize the rest of the system, exact numbers of molecules, and
molarities per liter of the region outside the solute.

Solvating chymotrypsin (charge +22) with exactly 22 Cl- needed a molarity worked
back from the volume (SEAMM job 599, 2026-12-14).
"""

import json
from pathlib import Path

import numpy as np
import pytest
import seamm

from molsystem import SystemDB
import packmol_step
from packmol_step.packmol import solute_volume_of

test_dir = Path(__file__).resolve().parent
AVOGADRO = 6.02214076e23
DIPEPTIDE = "CC(=O)NC(C)C(=O)NC"


def run(fluids, solute_charge=None, **settings):
    """get_input for a dipeptide read from a PDB file, with this charge (None for a
    solute without one), and these fluids and settings.

    Returns the molecules by definition, the files, the text, the cell, and the
    solute's solvent-excluded volume.
    """
    seamm.flowchart_variables = seamm.Variables()
    system_db = SystemDB(filename="file:neutral_db?mode=memory&cache=shared")
    tmp_db = SystemDB(filename="file:neutral_tmp_db?mode=memory&cache=shared")
    try:
        scratch = system_db.create_system(name="scratch")
        configuration = scratch.create_configuration(name="from SMILES")
        configuration.from_smiles(DIPEPTIDE, flavor="openbabel")
        system = system_db.create_system(name="solute")
        solute = system.create_configuration(name="from file")
        solute.from_pdb_text(configuration.to_pdb_text())
        if solute_charge is not None:
            solute.charge = solute_charge
        xyz = solute.atoms.get_coordinates(fractionals=False)
        solute_volume = solute_volume_of(xyz, solute.atoms.atomic_numbers)

        data = json.loads(
            (test_dir / "inputs" / "test_1_spherical_region.json").read_text()
        )
        data["molecules"]["value"] = [
            {
                "component": "solute",
                "source": "configuration",
                "definition": "solute/from file",
                "count": "1",
            }
        ] + [
            {
                "component": "fluid",
                "source": "SMILES",
                "definition": definition,
                "count": str(count),
                "measure": measure,
            }
            for definition, count, measure in fluids
        ]
        defaults = {
            "periodic": "Yes",
            "shape": "cubic",
            "dimensions": "given explicitly",
            "edge length": ("30", "Å"),
            "fluid amount": "using the density",
            "density": ("1.0", "g/ml"),
        }
        defaults.update(settings)
        for key, value in defaults.items():
            units = None
            if isinstance(value, tuple):
                value, units = value
            data[key] = {"value": str(value), "units": units}
        parameters = packmol_step.PackmolParameters()
        parameters.from_dict(data)
        P = parameters.current_values_to_dict(context=seamm.flowchart_variables._data)
        molecules, files, text, cell = packmol_step.Packmol.get_input(
            P, system_db, tmp_db, seamm.flowchart_variables
        )
    finally:
        system_db.close()
        tmp_db.close()
    by_name = {m["definition"]: m for m in molecules}
    return by_name, files, text, cell, solute_volume


def total_charge(molecules):
    return sum(m["number"] * m["charge"] for m in molecules.values())


@pytest.mark.unit
def test_neutralize_the_solute():
    m, files, text, cell, _ = run(
        [("O", 1, "proportion"), ("[Cl-]", "", "to neutralize")], solute_charge=3
    )
    assert m["[Cl-]"]["number"] == 3
    assert total_charge(m) == 0
    assert "Added 3 [Cl-] to neutralize the charge of +3" in text
    assert "Warning" not in text


@pytest.mark.unit
def test_salt_and_neutralize():
    """Na+ at a molarity, and Cl- for both it and the solute."""
    m, files, text, cell, solute_volume = run(
        [
            ("O", 1, "proportion"),
            ("[Na+]", 0.5, "molarity (mol/L)"),
            ("[Cl-]", "", "to neutralize"),
        ],
        solute_charge=-2,
    )
    liters = (30.0**3 - solute_volume) * 1.0e-27
    n_na = round(0.5 * AVOGADRO * liters)
    assert m["[Na+]"]["number"] == n_na > 0
    assert m["[Cl-]"]["number"] == n_na - 2
    assert total_charge(m) == 0


@pytest.mark.unit
def test_neutralize_with_the_volume_from_the_density():
    """The volume depends on the ions' mass and the ions on the volume."""
    m, files, text, cell, solute_volume = run(
        [
            ("O", 1, "proportion"),
            ("[Na+]", 0.5, "molarity (mol/L)"),
            ("[Cl-]", "", "to neutralize"),
        ],
        solute_charge=5,
        dimensions="calculated from the density",
        **{"fluid amount": "rounding this number of atoms"},
        **{"approximate number of atoms": "3000"},
    )
    assert total_charge(m) == 0
    assert m["[Cl-]"]["number"] == m["[Na+]"]["number"] + 5
    liters = (np.prod(cell) - solute_volume) * 1.0e-27
    assert m["[Na+]"]["number"] == pytest.approx(0.5 * AVOGADRO * liters, abs=1)


@pytest.mark.unit
def test_already_neutral():
    m, files, text, cell, _ = run(
        [("O", 1, "proportion"), ("[Cl-]", "", "to neutralize")], solute_charge=0
    )
    assert m["[Cl-]"]["number"] == 0
    assert "input_3.pdb" not in files["input.inp"]
    assert "no [Cl-] is needed" in text


@pytest.mark.unit
def test_warning_for_a_solute_without_charges():
    """A solute from a PDB file may well be charged without saying so."""
    m, files, text, cell, _ = run(
        [("O", 1, "proportion"), ("[Cl-]", "", "to neutralize")]
    )
    assert m["[Cl-]"]["number"] == 0
    assert "Warning: the solute has no charge" in text


@pytest.mark.unit
def test_exact_number():
    m, files, text, cell, _ = run(
        [("O", 1, "proportion"), ("CCO", 5, "number")], solute_charge=0
    )
    assert m["CCO"]["number"] == 5
    assert "number 5\n" in files["input.inp"]


@pytest.mark.unit
@pytest.mark.parametrize(
    "fluids, charge, message",
    [
        ([("[Na+]", "", "to neutralize")], 3, "same sign"),
        ([("[Mg+2]", "", "to neutralize")], -3, "exactly"),
        ([("CCO", "", "to neutralize")], 3, "no charge"),
        (
            [("[Na+]", "", "to neutralize"), ("[Cl-]", "", "to neutralize")],
            3,
            "Only one",
        ),
        ([("CCO", 2.5, "number")], 0, "whole number"),
    ],
)
def test_neutralize_errors(fluids, charge, message):
    with pytest.raises(RuntimeError, match=message):
        run([("O", 1, "proportion")] + fluids, solute_charge=charge)


@pytest.mark.unit
def test_molarity_outside_the_solute():
    m, files, text, cell, solute_volume = run(
        [("O", 1, "proportion"), ("[Na+]", 1.0, "molarity (mol/L)")],
        solute_charge=0,
    )
    assert 150 < solute_volume < 350  # a dipeptide, C6H12N2O2
    liters = (30.0**3 - solute_volume) * 1.0e-27
    assert m["[Na+]"]["number"] == round(AVOGADRO * liters)
    assert f"solvent-excluded volume is {solute_volume:.1f} Å^3" in text


@pytest.mark.unit
def test_volume_of_two_spheres():
    """Two overlapping carbon atoms: without a probe the exact union of the spheres;
    with one a little more, the crevice where they meet."""
    r, d = 1.7, 1.5
    lens = np.pi * (4 * r + d) * (2 * r - d) ** 2 / 12
    union = 2 * 4 / 3 * np.pi * r**3 - lens
    xyz = [[0, 0, 0], [d, 0, 0]]
    assert solute_volume_of(xyz, [6, 6], probe=0) == pytest.approx(union, rel=0.02)
    assert union < solute_volume_of(xyz, [6, 6]) < 1.15 * union


@pytest.mark.unit
def test_volume_of_one_sphere():
    """A probe cannot get into a single sphere, nor add to it. The grid adds a shell
    about 0.05 Å thick: 10% for one atom, about 2% for a protein."""
    exact = 4 / 3 * np.pi * 1.7**3
    volume = solute_volume_of([[0, 0, 0]], [6])
    assert exact < volume < 1.12 * exact


def fluid_density(molecules, cell, solute_volume):
    """The density (g/mL) of everything but the solute, outside the solute."""
    kg = sum(
        m["number"] * m["mass"].m_as("kg")
        for m in molecules.values()
        if m["type"] != "solute"
    )
    liters = (np.prod(cell) - solute_volume) * 1.0e-27
    return kg / liters


@pytest.mark.unit
@pytest.mark.parametrize(
    "settings",
    [
        {},  # a 30 Å cube filled using the density
        {
            "dimensions": "calculated from the density",
            "fluid amount": "rounding this number of atoms",
            "approximate number of atoms": "3000",
        },
    ],
)
def test_density_outside_the_solute(settings):
    """The fluid has the density requested in the region outside the solute."""
    m, files, text, cell, solute_volume = run(
        [
            ("O", 1, "proportion"),
            ("[Na+]", 0.5, "molarity (mol/L)"),
            ("[Cl-]", "", "to neutralize"),
        ],
        solute_charge=1,
        **settings,
    )
    water = m["O"]["mass"].m_as("kg")
    liters = (np.prod(cell) - solute_volume) * 1.0e-27
    # To within a molecule of water
    assert fluid_density(m, cell, solute_volume) == pytest.approx(
        1.0, abs=water / liters
    )
    printed = float(text.split("with a density of ")[1].split()[0])
    assert printed == pytest.approx(1.0, abs=water / liters)
