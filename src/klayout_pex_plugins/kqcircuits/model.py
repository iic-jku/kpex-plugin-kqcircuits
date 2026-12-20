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

"""Translate a resolved PEX25D scene into the disjoint prisms of a KQCircuits layered simulation.

KPEX ``occupied_scene_solids`` grows the solids of the scene and applies the PEX25D occupancy
rule: conductors take precedence over dielectrics, and dielectrics in the order of the resolved
scene (ascending wrap depth), so the innermost film wins. The background fills the rest of the
stack. KQCircuits thus receives prisms that only touch and never has to apply its own overlap rule.
This module groups the conductor prisms by layer and excitation. It takes their cross-sections on
the grid, leaving out a sliver that the grid rounds away.

Coordinates stay in scene grid units; the GDS database unit is the grid.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re
from typing import Dict, List, Optional, Set, Tuple

import klayout.db as kdb
from kpex.plugin_api.v1 import (
    ElectricalBody, ExportError, OccupiedPrism, OccupiedSceneSolids, OccupiedSolid, SolidKind,
    occupied_scene_solids, solver_body_names,
)
from kpex_protobuf.kpex.pex25d import pex25d_scene_pb2

PEC = 'pec'
RESERVED_MATERIALS = frozenset({PEC, 'vacuum'})


@dataclass(frozen=True)
class Prism:
    """One KQCircuits simulation layer: ``region`` extruded from ``zlow`` to ``zhigh``."""

    name: str
    region: kdb.Region
    zlow: int
    zhigh: int
    material: str
    excitation: Optional[int] = None
    """Capacitance excitation of a conductor: 0 for the ground net, then one per solver body."""


@dataclass(frozen=True)
class Excitation:
    number: int
    body: ElectricalBody
    solver_name: str


@dataclass(frozen=True)
class SimulationModel:
    grid: Fraction
    """Length of one grid unit in micrometres."""
    field: kdb.Box
    geometry: kdb.Box
    """Bounding box of the conductor geometry: every conductor but the ground plane, which spans the
    field, and the ground cutouts. Empty if the scene has neither."""
    zlow: int
    zhigh: int
    prisms: List[Prism]
    permittivities: Dict[str, float]
    """Relative permittivity of every dielectric material, by KQCircuits material name."""
    excitations: List[Excitation]
    """Excitation 0 is the ground net; the others follow the first appearance of a conductor with
    geometry. Bodies without geometry get none."""

    def um(self, grid_units: int) -> float:
        return float(Fraction(grid_units) * self.grid)


def touch_from_side(conductor: Prism, dielectric: Prism) -> bool:
    """Whether the two prisms share a sidewall: an interface of positive height and length.

    That needs overlapping height ranges and a common boundary edge. Prisms that only meet at a
    top or bottom face, a horizontal edge or a vertical corner line do not count. Two prisms touch
    from the side or from above or below, never both: a top or bottom face contact needs height
    ranges that merely abut.
    """
    if min(conductor.zhigh, dielectric.zhigh) <= max(conductor.zlow, dielectric.zlow):
        return False
    common = conductor.region.edges() & dielectric.region.edges()
    return common.length() > 0


def side_contacts(model: SimulationModel) -> List[Tuple[str, str]]:
    """The (conductor, dielectric) prism names of every sidewall interface, in prism order."""
    conductors = [p for p in model.prisms if p.material == PEC]
    dielectrics = [p for p in model.prisms if p.material != PEC]
    return [(c.name, d.name) for c in conductors for d in dielectrics if touch_from_side(c, d)]


def geometry_perimeter(model: SimulationModel) -> Fraction:
    """Perimeter in micrometres of the bounding box of the conductor geometry.

    The ground plane spans the field, so it counts only with its cutouts; a larger field margin
    must not coarsen the sidewall mesh. A scene with neither conductors nor cutouts has no sidewall
    to refine and gets the field's perimeter.
    """
    box = model.field if model.geometry.empty() else model.geometry
    return 2 * (box.width() + box.height()) * model.grid


class _Names:
    """Unique identifiers usable as KQCircuits layer and material names and in mesh-size patterns."""

    def __init__(self, reserved: frozenset = frozenset()):
        self.used: Set[str] = set(reserved)

    def unique(self, text: str) -> str:
        base = re.sub(r'[^A-Za-z0-9_]', '_', text) or 'unnamed'
        if base[0].isdigit():
            base = 'l' + base
        name, suffix = base, 2
        while name in self.used:
            name = f'{base}_{suffix}'
            suffix += 1
        self.used.add(name)
        return name


DEFAULT_FIELD_MARGIN_UM = 8.0
"""Field margin of scenes without a domain, in µm; the default of the KPEX FasterCap exporter."""


def grid_prisms(occupied: OccupiedSolid) -> Tuple[OccupiedPrism, ...]:
    """The prisms whose cross-section the grid holds, as the GDS layers hold nothing finer."""
    return tuple(prism for prism in occupied.prisms if not prism.region.is_empty())


def build_model(scene: pex25d_scene_pb2.PEX25DScene,
                field_margin_um: float = DEFAULT_FIELD_MARGIN_UM) -> SimulationModel:
    """Translate the scene; ``field_margin_um`` bounds it only if it declares no domain."""
    return _ModelBuilder(scene, field_margin_um).build()


class _ModelBuilder:

    def __init__(self, scene: pex25d_scene_pb2.PEX25DScene, field_margin_um: float):
        self.scene = scene
        self.field_margin_um = field_margin_um
        self.layer_names = _Names()

    def build(self) -> SimulationModel:
        scene = self.scene
        if not scene.HasField('ground_plane'):
            raise ExportError('The scene declares no ground plane; the KQCircuits capacitance '
                              'simulation needs it as the reference conductor (excitation 0)')

        occupied = occupied_scene_solids(scene, field_margin_um=self.field_margin_um)
        conductors, excitations = self.conductors(occupied)
        geometry = kdb.Box()
        ground = kdb.Region()
        for solid in occupied.solids:
            for prism in grid_prisms(solid):
                if solid.solid.kind is SolidKind.GROUND_PLANE:
                    ground += prism.region
                elif solid.solid.kind is SolidKind.CONDUCTOR:
                    geometry += prism.region.bbox()
        geometry += (kdb.Region(occupied.field) - ground).bbox()  # the ground cutouts

        materials = _Names(RESERVED_MATERIALS)
        permittivities: Dict[str, float] = {}
        prisms = list(conductors)
        for solid in occupied.solids:
            if solid.solid.kind is SolidKind.DIELECTRIC:
                dielectric = solid.solid.dielectric
            elif solid.solid.kind is SolidKind.BACKGROUND:
                dielectric = solid.solid.background
            else:
                continue
            material = materials.unique(solid.solid.name)
            permittivities[material] = dielectric.permittivity
            solid_prisms = grid_prisms(solid)
            for j, prism in enumerate(solid_prisms):
                label = solid.solid.name if len(solid_prisms) == 1 else f'{solid.solid.name}_{j + 1}'
                prisms.append(Prism(self.layer_names.unique(label), prism.region, prism.zlow, prism.zhigh,
                                    material))
        return SimulationModel(grid=occupied.grid_um, field=occupied.field, geometry=geometry,
                               zlow=occupied.zlow, zhigh=occupied.zhigh, prisms=prisms,
                               permittivities=permittivities, excitations=excitations)

    def conductors(self, occupied: OccupiedSceneSolids) -> Tuple[List[Prism], List[Excitation]]:
        """The ground plane prism first, then one prism per layer and excitation, with the excitations.

        Excitation 0 is the ground net. The other bodies are numbered in the order in which their
        first conductor geometry appears in the scene; a body without geometry has no prism and gets
        no excitation, so the capacitance matrix has no empty row or column.
        """
        names = solver_body_names(self.scene)
        prisms: List[Prism] = []
        excitations: List[Excitation] = []
        number_of: Dict[ElectricalBody, int] = {}
        regions: Dict[Tuple[str, int, int, int], kdb.Region] = {}
        for occupied_solid in occupied.solids:
            solid = occupied_solid.solid
            solid_prisms = grid_prisms(occupied_solid)
            match solid.kind:
                case SolidKind.GROUND_PLANE:
                    if not solid_prisms:
                        raise ExportError(f"The ground plane '{solid.name}' has no volume")
                    number_of[solid.body] = 0
                    excitations.append(Excitation(0, solid.body, names[solid.body]))
                    for prism in solid_prisms:
                        prisms.append(Prism(self.layer_names.unique(f'{solid.name}_ground'), prism.region,
                                            prism.zlow, prism.zhigh, PEC, 0))
                case SolidKind.CONDUCTOR:
                    if not solid_prisms:
                        continue
                    if solid.body not in number_of:
                        number_of[solid.body] = len(excitations)
                        excitations.append(Excitation(len(excitations), solid.body, names[solid.body]))
                    for prism in solid_prisms:
                        key = (solid.conductor_region.layer, number_of[solid.body], prism.zlow, prism.zhigh)
                        regions.setdefault(key, kdb.Region()).insert(prism.region)
                case SolidKind.DIELECTRIC | SolidKind.BACKGROUND:
                    pass  # after the conductors
                case _:
                    raise NotImplementedError(f'KQCircuits export of {solid.kind!r} solids is not implemented')
        for (layer, number, zlow, zhigh), region in regions.items():
            suffix = 'ground' if number == 0 else f'signal_{number}'
            prisms.append(Prism(self.layer_names.unique(f'{layer}_{suffix}'), region.merged(), zlow, zhigh,
                                PEC, number))
        return prisms, excitations
