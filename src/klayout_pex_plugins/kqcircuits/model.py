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

KPEX ``scene_solids`` grows the solids of the scene: vertical prisms, each a polygon region
between two heights. The PEX25D occupancy rule gives conductors precedence over dielectrics, and
dielectrics precedence in the order of the resolved scene (ascending wrap depth), so the innermost
film wins. The background fills the rest of the domain. This module resolves that precedence
itself, so KQCircuits receives prisms that only touch and never has to apply its own overlap rule.

Coordinates stay in scene grid units; the GDS database unit is the grid.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re
from typing import Dict, List, Optional, Set, Tuple

import klayout.db as kdb
from kpex.plugin_api.v1 import (
    ElectricalBody, ExportError, SceneSolids, SolidKind, scene_solids, solver_body_names,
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


Solid = Tuple[kdb.Region, int, int]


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
        if not scene.HasField('background'):
            raise ExportError('The scene declares no background dielectric')

        solids = scene_solids(scene, field_margin_um=self.field_margin_um)
        zlow, zhigh = self.vertical_extent(solids)
        field = kdb.Region(solids.field)
        conductors, excitations = self.conductors(solids, field, zlow, zhigh)
        geometry = kdb.Box()
        for prism in conductors[1:]:
            geometry += prism.region.bbox()
        geometry += (field - conductors[0].region).bbox()  # the ground cutouts
        conductor_solids = [(p.region, p.zlow, p.zhigh) for p in conductors]

        materials = _Names(RESERVED_MATERIALS)
        permittivities: Dict[str, float] = {}
        dielectric_solids: List[Tuple[str, str, List[Solid]]] = []
        for solid in solids.solids:
            if solid.kind is SolidKind.DIELECTRIC:
                material = materials.unique(solid.name)
                permittivities[material] = solid.dielectric.permittivity
                dielectric_solids.append((solid.name, material,
                                          [(p.region, p.zlow, p.zhigh) for p in solid.prisms]))
        background = scene.background
        material = materials.unique(background.name)
        permittivities[material] = background.permittivity
        dielectric_solids.append((background.name, material, [(field, zlow, zhigh)]))

        prisms = list(conductors)
        prisms += self.carve(dielectric_solids, conductor_solids, zlow, zhigh)
        return SimulationModel(grid=solids.grid_um, field=solids.field, geometry=geometry, zlow=zlow,
                               zhigh=zhigh, prisms=prisms, permittivities=permittivities,
                               excitations=excitations)

    def vertical_extent(self, solids: SceneSolids) -> Tuple[int, int]:
        """The vertical extent of the simulation box, which ``scene_solids`` leaves open.

        It is the domain's. A scene without DOMAIN_BOX or DOMAIN_MARGIN gets the field margin in Z
        as well, but only upward from the top of the ground plane. The domain may start at the top
        of the ground plane, so the extent is widened to contain the ground plane.
        """
        domain = self.scene.domain
        ground = self.scene.ground_plane
        origins = pex25d_scene_pb2.ResolvedDomain
        if domain.origin in (origins.ORIGIN_DOMAIN_BOX, origins.ORIGIN_DOMAIN_MARGIN):
            z0, z1 = domain.box.lower_left.z, domain.box.upper_right.z
        elif domain.origin == origins.ORIGIN_UNSPECIFIED:
            # The field is the geometry bounds grown by the margin, in whole grid units
            bounds = domain.geometry_bounds
            margin = bounds.lower_left.x - solids.field.left
            z0, z1 = ground.zhigh, bounds.upper_right.z + margin
        else:
            raise NotImplementedError(f'Vertical extent of a domain with origin {domain.origin}')
        zlow = min(z0, ground.zlow)
        zhigh = max(z1, ground.zhigh)
        if zhigh <= zlow:
            raise ExportError('The scene domain has no height')
        return zlow, zhigh

    def conductors(self, solids: SceneSolids, field: kdb.Region,
                   zlow: int, zhigh: int) -> Tuple[List[Prism], List[Excitation]]:
        """The ground plane prism first, then one prism per layer and excitation, with the excitations.

        Excitation 0 is the ground net. The other bodies are numbered in the order in which their
        first conductor geometry appears in the scene; a body without geometry has no prism and gets
        no excitation, so the capacitance matrix has no empty row or column.
        """
        names = solver_body_names(self.scene)
        prisms: List[Prism] = []
        excitations: List[Excitation] = []
        number_of: Dict[ElectricalBody, int] = {}
        regions: Dict[Tuple[str, int], kdb.Region] = {}
        for solid in solids.solids:
            match solid.kind:
                case SolidKind.GROUND_PLANE:
                    if not solid.prisms:
                        raise ExportError(f"The ground plane '{solid.name}' has no volume")
                    (prism,) = solid.prisms
                    prisms.append(Prism(self.layer_names.unique(f'{solid.name}_ground'), prism.region,
                                        prism.zlow, prism.zhigh, PEC, 0))
                    number_of[solid.body] = 0
                    excitations.append(Excitation(0, solid.body, names[solid.body]))
                case SolidKind.CONDUCTOR:
                    layer = solid.conductor_region.layer
                    for prism in solid.prisms:
                        if not (prism.region - field).is_empty() or prism.zlow < zlow or prism.zhigh > zhigh:
                            raise ExportError(f"Conductor '{solid.name}' on '{layer}' extends beyond "
                                              f"the scene domain")
                        if solid.body not in number_of:
                            number_of[solid.body] = len(excitations)
                            excitations.append(Excitation(len(excitations), solid.body, names[solid.body]))
                        regions.setdefault((layer, number_of[solid.body]), kdb.Region()).insert(prism.region)
                case SolidKind.DIELECTRIC:
                    pass  # carved after the conductors
                case _:
                    raise NotImplementedError(f'KQCircuits export of {solid.kind!r} solids is not implemented')
        layers = {layer.name: layer for layer in self.scene.layers}
        for (layer_name, number), region in regions.items():
            layer = layers[layer_name]
            suffix = 'ground' if number == 0 else f'signal_{number}'
            prisms.append(Prism(self.layer_names.unique(f'{layer_name}_{suffix}'), region.merged(),
                                layer.zlow, layer.zhigh, PEC, number))
        return prisms, excitations

    def carve(self, dielectrics: List[Tuple[str, str, List[Solid]]], conductors: List[Solid],
              zlow: int, zhigh: int) -> List[Prism]:
        """Apply the occupancy rule slab by slab and merge equal slabs back into prisms."""
        levels = {zlow, zhigh}
        for _, _, solids in dielectrics:
            levels.update(z for _, a, b in solids for z in (a, b))
        levels.update(z for _, a, b in conductors for z in (a, b))
        levels = sorted(z for z in levels if zlow <= z <= zhigh)
        slabs = list(zip(levels[:-1], levels[1:]))

        def covering(solids: List[Solid], a: int, b: int) -> kdb.Region:
            region = kdb.Region()
            for shape, low, high in solids:
                if low <= a and b <= high:
                    region += shape
            return region.merged()

        occupied = [covering(conductors, a, b) for a, b in slabs]
        prisms: List[Prism] = []
        for name, material, solids in dielectrics:
            pieces: List[Tuple[kdb.Region, int, int]] = []
            for i, (a, b) in enumerate(slabs):
                own = covering(solids, a, b)
                if own.is_empty():
                    continue
                piece = own - occupied[i]
                occupied[i] = (occupied[i] + own).merged()
                if piece.is_empty():
                    continue
                if pieces and pieces[-1][2] == a and (pieces[-1][0] ^ piece).is_empty():
                    pieces[-1] = (pieces[-1][0], pieces[-1][1], b)
                else:
                    pieces.append((piece, a, b))
            for j, (region, a, b) in enumerate(pieces):
                label = name if len(pieces) == 1 else f'{name}_{j + 1}'
                prisms.append(Prism(self.layer_names.unique(label), region, a, b, material))
        return prisms
