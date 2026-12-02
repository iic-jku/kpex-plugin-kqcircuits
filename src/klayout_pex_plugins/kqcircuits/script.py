#
# --------------------------------------------------------------------------------
# SPDX-FileCopyrightText: 2026 Martin Jan Köhler and Harald Pretl
# Johannes Kepler University, Institute for Integrated Circuits.
#
# This file is part of kpex-plugin-kqcircuits
# (see https://github.com/iic-jku/kpex-plugin-kqcircuits).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>.
# SPDX-License-Identifier: GPL-3.0-or-later
# --------------------------------------------------------------------------------
#

"""Write the KQCircuits simulation script, its GDS geometry and its excitation map."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Mapping

import klayout.db as kdb

from .model import SimulationModel, geometry_perimeter, side_contacts

SIDE_MESH_DIVISIONS = 100
"""The default sidewall mesh size is the perimeter of the conductor geometry's bounding box divided by this."""
SIDE_MESH_SLOPE = 0.5

GDS_CELL = 'pex25d'

REQUIRED_KQCIRCUITS = '4.9.20'
"""The first KQCircuits release with ``GdsSimulation`` and ``ElmerWorkflow``, which the script uses."""

SCRIPT_TEMPLATE = '''\
"""KQCircuits capacitance simulation of PEX25D scene {title}.

Written by kpex-plugin-kqcircuits from a resolved PEX25D scene; edit the export, not this file.
Run it with a Python that has KQCircuits {required} or later installed:

    python {script_name}

It loads `{gds_name}` into `PEX25DGdsSimulation`, a `GdsSimulation` with one simulation layer
per GDS layer, and exports an Elmer capacitance simulation into `{output_name}/`, replacing
what is there. Running the script printed at the end meshes and solves it.

The conductors keep the nets of the scene instead of excitations derived from ports and
connectivity: excitation 0 is the ground net, and `EXCITATIONS` (also in `{excitations_name}`)
names the bodies of the capacitance matrix rows and columns.

Mesh refinement: `MESH_SIZE` refines the mesh on every sidewall interface, where a dielectric
touches a conductor only from the side, with KQCircuits `mesh_size` entries
`'<conductor>&<dielectric>': [size, expansion distance, slope]` (lengths in µm). All of them use
`SIDE_MESH_SIZE`, by default `[s, s, 0.5]` with s = 1/{divisions} of the perimeter of the bounding
box of the conductor geometry ({perimeter} µm): the conductors and ground cutouts, not the domain.
This is only a starting point: tune `SIDE_MESH_SIZE` or individual entries, add for example a
`'global_max'`, and check that the capacitance matrix converges.
Entries of `SOLUTION['mesh_size']` add to `MESH_SIZE` and take precedence over it.
"""

from importlib import metadata
from pathlib import Path
import shutil

REQUIRED_KQCIRCUITS = {required!r}  # the first release with GdsSimulation and ElmerWorkflow
KQCIRCUITS_MODULES = (
    "kqcircuits",
    "kqcircuits.simulations.gds_simulation",
    "kqcircuits.simulations.export.elmer.workflow",
)

try:
    from kqcircuits.pya_resolver import pya
    from kqcircuits.simulations.export.elmer.elmer_export import export_elmer
    from kqcircuits.simulations.export.elmer.elmer_solution import ElmerCapacitanceSolution
    from kqcircuits.simulations.export.elmer.workflow import ElmerWorkflow
    from kqcircuits.simulations.gds_simulation import GdsSimulation
except ModuleNotFoundError as exc:
    if exc.name not in KQCIRCUITS_MODULES:
        raise  # a dependency of KQCircuits is missing, not KQCircuits itself
    if exc.name == "kqcircuits":
        found = "this Python has no KQCircuits"
    else:
        try:
            found = f"this Python has KQCircuits {{metadata.version('kqcircuits')}}"
        except metadata.PackageNotFoundError:
            found = "this Python has an older KQCircuits"
    raise SystemExit(
        f"{{Path(__file__).name}} needs KQCircuits {{REQUIRED_KQCIRCUITS}} or later, "
        f"with GdsSimulation and ElmerWorkflow, but {{found}} ({{exc}}). "
        f"See https://github.com/iic-jku/kpex-plugin-kqcircuits#run-the-script"
    ) from exc

HERE = Path(__file__).resolve().parent
INPUT_GDS = HERE / {gds_name!r}
OUTPUT_PATH = HERE / {output_name!r}

NAME = {name!r}
DBU = {dbu!r}  # µm, the scene grid

# (GDS layer, simulation layer, bottom µm, top µm, material, excitation or None for a dielectric)
LAYERS = {layers}

MATERIALS = {materials}

# Excitation number: solver body name (0 is the ground net)
EXCITATIONS = {excitations}

SIDE_MESH_SIZE = {side_mesh_size}  # [size, expansion distance, slope], µm

MESH_SIZE = {mesh_size}

SOLUTION = {solution}

WORKFLOW = {workflow}


class PEX25DGdsSimulation(GdsSimulation):
    """Prisms of a resolved PEX25D scene; conductors are pec, dielectrics have their own materials."""

    def build(self):
        for (layer, datatype), name, bottom, top, material, excitation in LAYERS:
            region = pya.Region(self.cell.begin_shapes_rec(self.layout.layer(layer, datatype))).merged()
            params = {{"material": material}}
            if excitation is not None:
                params["excitation"] = excitation
            self.insert_layer(name, region, bottom, top, **params)

    def _split_metal_layers_by_excitation(self):
        """Keep the excitations of the scene's nets, which `build` already set."""


def main():
    layout = pya.Layout()
    layout.dbu = DBU
    simulation = PEX25DGdsSimulation(
        layout,
        input_gds=str(INPUT_GDS),
        name=NAME,
        material_dict=MATERIALS,
        use_ports=False,
        small_shape_area=0.0,
    )
    solution = {{**SOLUTION, "mesh_size": {{**MESH_SIZE, **SOLUTION.get("mesh_size", {{}})}}}}
    # Start empty: export_elmer keeps an existing GDS, which would be stale after a new export.
    # Only a missing directory is fine; any other failure to remove it is reported as such.
    try:
        shutil.rmtree(OUTPUT_PATH)
    except FileNotFoundError:
        pass
    OUTPUT_PATH.mkdir()
    script = export_elmer(
        [(simulation, ElmerCapacitanceSolution(**solution))],
        path=OUTPUT_PATH,
        workflow=ElmerWorkflow(**WORKFLOW),
    )
    print(f"Elmer capacitance simulation exported; run it with: {{script}}")


if __name__ == "__main__":
    main()
'''


def _literal(value: Any) -> str:
    """A Python literal, with one top-level item per line."""
    if isinstance(value, dict) and value:
        return '{\n' + ''.join(f'    {key!r}: {item!r},\n' for key, item in value.items()) + '}'
    return repr(value)


def write_outputs(model: SimulationModel, *, output_dir: Path, prefix: str, title: str, name: str,
                  solution: Mapping[str, Any], workflow: Mapping[str, Any]) -> List[str]:
    """Write ``<prefix>sim.py`` (returned first), ``<prefix>geometry.gds`` and ``<prefix>excitations.json``."""
    script_path = output_dir / f'{prefix}sim.py'
    gds_path = output_dir / f'{prefix}geometry.gds'
    excitations_path = output_dir / f'{prefix}excitations.json'

    layout = kdb.Layout()
    layout.dbu = float(model.grid)
    cell = layout.create_cell(GDS_CELL)
    rows = []
    for number, prism in enumerate(model.prisms, start=1):
        cell.shapes(layout.layer(number, 0)).insert(prism.region)
        rows.append(((number, 0), prism.name, model.um(prism.zlow), model.um(prism.zhigh),
                     prism.material, prism.excitation))

    exact_perimeter = geometry_perimeter(model)
    perimeter = float(exact_perimeter)
    size = float(exact_perimeter / SIDE_MESH_DIVISIONS)  # divided exactly, so 124.4 µm gives 1.244
    contacts = side_contacts(model)
    mesh_size = ('{\n' + ''.join(f'    {f"{c}&{d}"!r}: SIDE_MESH_SIZE,\n' for c, d in contacts) + '}'
                 if contacts else '{}')

    excitations: Dict[int, str] = {e.number: e.solver_name for e in model.excitations}
    materials = {material: {'permittivity': eps} for material, eps in model.permittivities.items()}
    script = SCRIPT_TEMPLATE.format(
        title=title, required=REQUIRED_KQCIRCUITS,
        script_name=script_path.name, gds_name=gds_path.name, excitations_name=excitations_path.name,
        output_name=f'{prefix}elmer', name=name, dbu=float(model.grid),
        layers='[\n' + ''.join(f'    {row!r},\n' for row in rows) + ']',
        materials=_literal(materials), excitations=_literal(excitations),
        perimeter=perimeter, divisions=SIDE_MESH_DIVISIONS,
        side_mesh_size=repr([size, size, SIDE_MESH_SLOPE]), mesh_size=mesh_size,
        solution=_literal(dict(solution)), workflow=_literal(dict(workflow)))

    payload = dict(
        schema_version=1,
        simulation=name,
        excitations=[dict(excitation=e.number, kind=e.body.kind.value, name=e.body.name,
                          solver_name=e.solver_name) for e in model.excitations])

    layout.write(str(gds_path))
    script_path.write_text(script, encoding='utf-8')
    excitations_path.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    return [str(script_path), str(gds_path), str(excitations_path)]
