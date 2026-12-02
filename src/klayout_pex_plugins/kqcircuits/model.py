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

Every PEX25D solid is a vertical prism: a polygon region between two heights. The PEX25D occupancy
rule gives conductors precedence over dielectrics, and dielectrics precedence in the order of the
resolved scene (ascending wrap depth), so the innermost film wins. The background fills the rest of
the domain. This module resolves that precedence itself, so KQCircuits receives prisms that only
touch and never has to apply its own overlap rule.

Coordinates stay in scene grid units; the GDS database unit is the grid.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import re
from typing import Any, Dict, List, Optional, Set, Tuple

import klayout.db as kdb
from kpex.plugin_api.v1 import (
    ElectricalBody, ExportError, GroundGeometryError,
    check_native_ground_coordinate, conductor_body, ground_body, region_of,
    retained_ground_region, solver_body_names,
)
from kpex_protobuf.kpex.pex25d import pex25d_dielectric_pb2, pex25d_scene_pb2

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
    try:
        return _ModelBuilder(scene, field_margin_um).build()
    except GroundGeometryError as exc:
        raise ExportError(f'Scene geometry cannot be represented: {exc}') from exc


class _ModelBuilder:

    def __init__(self, scene: pex25d_scene_pb2.PEX25DScene, field_margin_um: float):
        self.scene = scene
        if not scene.units.grid_denominator or not scene.units.grid_numerator:
            raise ExportError('The scene declares no grid')
        self.grid = Fraction(scene.units.grid_numerator, scene.units.grid_denominator)
        self.field_margin = round(Fraction(str(field_margin_um)) / self.grid)
        """Field margin in grid units, rounded to the grid."""
        self.layers = {layer.name: layer for layer in scene.layers}
        self.dielectrics = {dielectric.name: dielectric for dielectric in scene.dielectrics}
        self.layer_names = _Names()

    def build(self) -> SimulationModel:
        scene = self.scene
        if not scene.HasField('ground_plane'):
            raise ExportError('The scene declares no ground plane; the KQCircuits capacitance '
                              'simulation needs it as the reference conductor (excitation 0)')
        if not scene.HasField('background'):
            raise ExportError('The scene declares no background dielectric')

        field_box, zlow, zhigh = self.domain()
        field = kdb.Region(field_box)
        conductors, excitations = self.conductors(field, zlow, zhigh)
        geometry = kdb.Box()
        for prism in conductors[1:]:
            geometry += prism.region.bbox()
        geometry += (field - conductors[0].region).bbox()  # the ground cutouts
        solids = [(p.region, p.zlow, p.zhigh) for p in conductors if p.zhigh > p.zlow]

        materials = _Names(RESERVED_MATERIALS)
        permittivities: Dict[str, float] = {}
        dielectric_solids: List[Tuple[str, str, List[Solid]]] = []
        for dielectric in scene.dielectrics:
            material = materials.unique(dielectric.name)
            permittivities[material] = dielectric.permittivity
            dielectric_solids.append((dielectric.name, material, self.dielectric_solids(dielectric, field)))
        background = scene.background
        material = materials.unique(background.name)
        permittivities[material] = background.permittivity
        dielectric_solids.append((background.name, material, [(field, zlow, zhigh)]))

        prisms = list(conductors)
        prisms += self.carve(dielectric_solids, solids, zlow, zhigh)
        return SimulationModel(grid=self.grid, field=field_box, geometry=geometry, zlow=zlow, zhigh=zhigh,
                               prisms=prisms, permittivities=permittivities, excitations=excitations)

    def domain(self) -> Tuple[kdb.Box, int, int]:
        """The lateral field and the vertical extent of the simulation box.

        A scene without DOMAIN_BOX or DOMAIN_MARGIN gets ``field_margin`` around its finite
        geometry, applied like a DOMAIN_MARGIN: in X and Y on both sides, in Z only upward from
        the top of the ground plane. The domain may start at the top of the ground plane, so the
        box is extended to contain the ground plane.
        """
        scene = self.scene
        origins = pex25d_scene_pb2.ResolvedDomain
        ground = scene.ground_plane
        if scene.HasField('domain') and scene.domain.origin != origins.ORIGIN_UNSPECIFIED:
            box = scene.domain.box
            x0, y0, x1, y1 = box.lower_left.x, box.lower_left.y, box.upper_right.x, box.upper_right.y
            z0, z1 = box.lower_left.z, box.upper_right.z
        else:
            # The resolver fills geometry_bounds only when there is finite geometry
            if not (scene.HasField('domain') and scene.domain.HasField('geometry_bounds')):
                raise ExportError('The scene declares neither DOMAIN_BOX nor DOMAIN_MARGIN and has no '
                                  'finite geometry to place a field margin around; the finite-element '
                                  'model needs a bounded domain')
            bounds, m = scene.domain.geometry_bounds, self.field_margin
            x0, y0 = bounds.lower_left.x - m, bounds.lower_left.y - m
            x1, y1 = bounds.upper_right.x + m, bounds.upper_right.y + m
            z0, z1 = ground.zhigh, bounds.upper_right.z + m
        for value in (x0, y0, x1, y1):
            check_native_ground_coordinate(value)
        if x1 <= x0 or y1 <= y0:
            raise ExportError('The scene domain has no lateral extent')
        zlow = min(z0, ground.zlow)
        zhigh = max(z1, ground.zhigh)
        if zhigh <= zlow:
            raise ExportError('The scene domain has no height')
        return kdb.Box(x0, y0, x1, y1), zlow, zhigh

    def conductors(self, field: kdb.Region, zlow: int, zhigh: int) -> Tuple[List[Prism], List[Excitation]]:
        """The ground plane prism first, then one prism per layer and excitation, with the excitations.

        Excitation 0 is the ground net. The other bodies are numbered in the order in which their
        first conductor geometry appears in the scene; a body without geometry has no prism and gets
        no excitation, so the capacitance matrix has no empty row or column.
        """
        scene = self.scene
        ground = scene.ground_plane
        retained = retained_ground_region(ground, field)
        if retained.is_empty():
            raise ExportError('Ground cutouts remove the complete ground plane inside the domain')
        prisms = [Prism(self.layer_names.unique(f'{ground.name}_ground'), retained,
                        ground.zlow, ground.zhigh, PEC, 0)]

        names = solver_body_names(scene)
        ground_net = ground_body(scene)
        excitations = [Excitation(0, ground_net, names[ground_net])]
        number_of = {ground_net: 0}
        regions: Dict[Tuple[str, int], kdb.Region] = {}
        for conductor in scene.conductors:
            body = conductor_body(conductor)
            for conductor_region in conductor.regions:
                layer = self.layers.get(conductor_region.layer)
                if layer is None:
                    raise ExportError(f"Conductor '{conductor.name}' has geometry on "
                                      f"'{conductor_region.layer}', which the scene does not declare")
                region = region_of(conductor_region)
                if region.is_empty():
                    continue
                if not (region - field).is_empty() or layer.zlow < zlow or layer.zhigh > zhigh:
                    raise ExportError(f"Conductor '{conductor.name}' on '{layer.name}' extends "
                                      f"beyond the scene domain")
                if body not in number_of:
                    number_of[body] = len(excitations)
                    excitations.append(Excitation(len(excitations), body, names[body]))
                regions.setdefault((layer.name, number_of[body]), kdb.Region()).insert(region)
        for (layer_name, number), region in regions.items():
            layer = self.layers[layer_name]
            suffix = 'ground' if number == 0 else f'signal_{number}'
            prisms.append(Prism(self.layer_names.unique(f'{layer_name}_{suffix}'), region.merged(),
                                layer.zlow, layer.zhigh, PEC, number))
        return prisms, excitations

    def footprint(self, layer_name: str) -> kdb.Region:
        """Every conductor's geometry on one layer, unioned across nets."""
        region = kdb.Region()
        for conductor in self.scene.conductors:
            for conductor_region in conductor.regions:
                if conductor_region.layer == layer_name:
                    region += region_of(conductor_region)
        return region.merged()

    def dielectric_solids(self, dielectric: Any, field: kdb.Region) -> List[Solid]:
        """The prisms of one dielectric before precedence, as in the FasterCap model builder."""
        kinds = pex25d_dielectric_pb2
        if dielectric.kind == kinds.DIELECTRIC_KIND_SIMPLE:
            if dielectric.zhigh <= dielectric.zlow:
                return []
            return [(field, dielectric.zlow, dielectric.zhigh)]
        if dielectric.kind != kinds.DIELECTRIC_KIND_CONFORMAL:
            raise ExportError(f"Dielectric '{dielectric.name}' has no kind")

        # A film grows around its WRAPS chain's root and, if it covers the field, also lies as a
        # slab on everything the grown part does not cover. Both start at the root's bottom face.
        ground = self.scene.ground_plane
        if dielectric.root in self.layers:
            root = self.layers[dielectric.root]
            footprint, root_zlow, root_zhigh = self.footprint(root.name), root.zlow, root.zhigh
        elif dielectric.root == ground.name:
            footprint = retained_ground_region(ground, field)
            root_zlow, root_zhigh = ground.zlow, ground.zhigh
        else:
            raise ExportError(f"Dielectric '{dielectric.name}' is rooted on '{dielectric.root}', "
                              f"which the scene does not declare")
        lateral, over = self.chain_offsets(dielectric)
        grown = (footprint.sized(lateral) if lateral else footprint) & field
        solids: List[Solid] = []
        if not grown.is_empty() and root_zhigh + over > root_zlow:
            solids.append((grown, root_zlow, root_zhigh + over))
        if dielectric.thickness_on_field > 0:
            solids.append((field - grown, root_zlow, root_zlow + dielectric.thickness_on_field))
        return solids

    def chain_offsets(self, dielectric: Any) -> Tuple[int, int]:
        """Sum the beside and over thicknesses of the conformal films down the WRAPS chain."""
        lateral = over = 0
        name: Optional[str] = dielectric.name
        seen: Set[str] = set()
        while name in self.dielectrics:
            if name in seen:
                raise ExportError(f"WRAPS chain through '{name}' is cyclic")
            seen.add(name)
            film = self.dielectrics[name]
            if film.kind == pex25d_dielectric_pb2.DIELECTRIC_KIND_CONFORMAL:
                lateral += film.thickness_beside_wrapped
                over += film.thickness_over_wrapped
            name = film.wraps
        return lateral, over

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
