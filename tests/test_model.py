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

"""Prisms of the KQCircuits model against volumes computed by hand from two_nets.pex25d.

All lengths are grid units (1 nm). The domain is x -2000..5000, y -2000..4000 (area 42e6) and the
model spans z -400 (ground plane bottom) to 3400. Metal 1 holds A (1000 x 500) and B (1000 x 1000),
so its footprint is M = 1.5e6; the via is 200 x 200. Conformal lint grows 100 beside met1
(footprint G = 1200 x 700 + 1200 x 1200 = 2.28e6), cap another 100 (G2 = 1400 x 900 + 1400 x 1400
= 3.22e6).

Sidewall interfaces follow from the same prisms. The conductor geometry spans x 0..3000 and
y 0..2000, so the perimeter of its bounding box is 10 µm, whatever the domain.
"""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
import itertools
from pathlib import Path
from typing import TYPE_CHECKING, Dict

import klayout.db as kdb
import pytest

if TYPE_CHECKING:
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene

from kpex import pex25d
from kpex.plugin_api.v1 import ExportError, SolidKind, occupied_scene_solids
from kpex_protobuf.kpex.pex25d import pex25d_scene_pb2
from klayout_pex_plugins.kqcircuits.model import (
    Prism, SimulationModel, build_model, geometry_perimeter, side_contacts, touch_from_side,
)

FIELD = 7000 * 6000
M = 500_000 + 1_000_000
VIA = 200 * 200
G = 1200 * 700 + 1200 * 1200
G2 = 1400 * 900 + 1400 * 1400


def volumes(model: SimulationModel) -> Dict[str, int]:
    """Volume of each material, with conductors keyed by excitation."""
    result: Dict[str, int] = defaultdict(int)
    for prism in model.prisms:
        key = prism.material if prism.excitation is None else f'excitation {prism.excitation}'
        result[key] += prism.region.area() * (prism.zhigh - prism.zlow)
    return dict(result)


def test_prisms_fill_the_domain_without_overlap(scene: PEX25DScene):
    model = build_model(scene)
    assert (model.zlow, model.zhigh) == (-400, 3400)
    assert sum(volumes(model).values()) == FIELD * 3800
    for a, b in itertools.combinations(model.prisms, 2):
        if min(a.zhigh, b.zhigh) > max(a.zlow, b.zlow):
            assert (a.region & b.region).area() == 0, (a.name, b.name)


def test_conductor_volumes(scene: PEX25DScene):
    found = volumes(build_model(scene))
    assert found['excitation 0'] == FIELD * 400                              # ground plane
    assert found['excitation 1'] == 500_000 * 400 * 2 + VIA * 600            # A: met1, via1, met2
    assert found['excitation 2'] == 1_000_000 * 400                          # B
    assert found['excitation 3'] == 1000 * 500 * 400                         # floating F on met2


def test_dielectric_volumes_follow_the_occupancy_rule(scene: PEX25DScene):
    found = volumes(build_model(scene))
    assert found['fox'] == FIELD * 1000
    # lint: grown to z 1500 around met1 and the via stub, plus 50 on the field
    lint = G * 500 - M * 400 - VIA * 100 + (FIELD - G) * 50
    assert found['lint'] == lint
    # cap: grown to z 1600 except where lint, metal and via are, plus 100 on the field minus lint's 50
    cap = G2 * 600 - G * 500 - VIA * 100 - (G2 - G) * 50 + (FIELD - G2) * 50
    assert found['cap'] == cap
    # ild: the band z 1000..2000 minus the films, met1 and the via
    assert found['ild'] == FIELD * 1000 - M * 400 - VIA * 600 - lint - cap
    # air: z 2000..3400 minus met2 of A and F
    assert found['air'] == FIELD * 1400 - 2 * 500_000 * 400
    assert build_model(scene).permittivities == {'fox': 3.9, 'lint': 7.3, 'cap': 5.0, 'ild': 4.1, 'air': 1.0}


def test_ground_cutout_opens_the_ground_plane(scene: PEX25DScene):
    opening = scene.ground_plane.cutouts.add()
    for x, y in [(-1000, -1000), (0, -1000), (0, 0), (-1000, 0)]:
        opening.polygon.outer.points.add(x=x, y=y)
    model = build_model(scene)
    (ground,) = [p for p in model.prisms if p.excitation == 0]
    assert ground.region.area() == FIELD - 1000 * 1000
    found = volumes(model)
    assert found['excitation 0'] == (FIELD - 1000 * 1000) * 400
    # fox wraps the ground plane (resolved z -400..1000), so it fills the opening
    assert found['fox'] == FIELD * 1000 + 1000 * 1000 * 400
    assert sum(found.values()) == FIELD * 3800


def test_conformal_film_on_the_ground_plane(scene: PEX25DScene):
    # Without fox, lint as a film on the ground plane covers it 100 thick. The plane spans the
    # field, so nothing is left for the 50 on the field.
    fox = next(i for i, d in enumerate(scene.dielectrics) if d.name == 'fox')
    del scene.dielectrics[fox]
    lint = next(d for d in scene.dielectrics if d.name == 'lint')
    lint.wraps = lint.root = scene.ground_plane.name
    found = volumes(build_model(scene))
    assert found['lint'] == FIELD * 100
    assert sum(found.values()) == FIELD * 3800


def test_conductor_outside_the_domain_is_rejected(scene: PEX25DScene):
    scene.domain.box.upper_right.x = 2500  # cuts conductor B (x 2000..3000)
    with pytest.raises(ExportError, match="The conductor 'B' on 'met1' extends beyond the export field"):
        build_model(scene)


def test_conductor_without_geometry_gets_no_excitation(scene: PEX25DScene):
    # B's only region is empty, so F, which follows it, becomes excitation 2 instead of 3
    b = next(c for c in scene.conductors if c.name == 'B')
    del b.regions[:]
    model = build_model(scene)
    assert [(e.number, e.solver_name) for e in model.excitations] == [(0, 'subs'), (1, 'neta'), (2, 'F')]
    assert sorted({p.excitation for p in model.prisms if p.excitation is not None}) == [0, 1, 2]
    found = volumes(model)
    assert found['excitation 2'] == 1000 * 500 * 400                         # floating F on met2
    assert 'excitation 3' not in found
    assert sum(found.values()) == FIELD * 3800


def test_excitations_follow_the_first_conductor_with_geometry(scene: PEX25DScene):
    # A conductor of netb without geometry comes first; netb is numbered where B appears
    existing = [conductor.SerializeToString() for conductor in scene.conductors]
    del scene.conductors[:]
    scene.conductors.add(name='B0', net='netb')
    for data in existing:
        scene.conductors.add().ParseFromString(data)
    model = build_model(scene)
    assert [e.solver_name for e in model.excitations] == ['subs', 'neta', 'netb', 'F']


def test_scene_without_domain_or_finite_geometry_is_rejected(scene: PEX25DScene):
    scene.ClearField('domain')
    with pytest.raises(ExportError, match='neither a domain nor finite geometry'):
        build_model(scene)


def without_domain(scene: PEX25DScene) -> PEX25DScene:
    """The scene as resolved without DOMAIN_MARGIN: only the geometry bounds remain."""
    scene.domain.ClearField('box')
    scene.domain.ClearField('applied_margin')
    scene.domain.origin = pex25d_scene_pb2.ResolvedDomain.ORIGIN_UNSPECIFIED
    return scene


@pytest.mark.parametrize('margin_um, field, zhigh', [
    # The conductors span x 0..3000, y 0..2000 and z 1000..2400 (met1 to met2)
    pytest.param(None, (-8000, -8000, 11000, 10000), 10400, id='default-8um'),
    pytest.param(0, (0, 0, 3000, 2000), 2400, id='zero'),
    pytest.param(1.5, (-1500, -1500, 4500, 3500), 3900, id='1.5um'),
    # Rounded up to whole grid units, so the field never falls short of the margin
    pytest.param(0.001, (-1, -1, 3001, 2001), 2401, id='one-grid-unit'),
    pytest.param(0.0014, (-2, -2, 3002, 2002), 2402, id='rounded-up-to-the-grid'),
])
def test_field_margin_bounds_a_scene_without_domain(scene: PEX25DScene, margin_um, field, zhigh):
    scene = without_domain(scene)
    model = build_model(scene) if margin_um is None else build_model(scene, margin_um)
    assert model.field == kdb.Box(*field)
    # Z grows only upward; the bottom is the ground plane's
    assert (model.zlow, model.zhigh) == (-400, zhigh)
    assert sum(volumes(model).values()) == kdb.Box(*field).area() * (zhigh + 400)


@pytest.fixture
def nm_scene(scene_path: Path) -> PEX25DScene:
    return pex25d.resolve(pex25d.read(str(scene_path.with_name('two_nets_nm.pex25d'))))


@pytest.mark.parametrize('declared_domain', [True, False])
def test_scene_in_nanometres_gives_the_same_model(scene: PEX25DScene, nm_scene: PEX25DScene,
                                                   declared_domain: bool):
    # The nm scene's grid of 1 nm is the µm scene's 0.001 µm, so the grid units agree. Without a
    # domain, the default 8 µm field margin is 8000 grid units in both, in X, Y and Z.
    if not declared_domain:
        scene, nm_scene = without_domain(scene), without_domain(nm_scene)
    um_model, nm_model = build_model(scene), build_model(nm_scene)
    assert nm_model.grid == um_model.grid == Fraction(1, 1000)
    assert (nm_model.field, nm_model.zlow, nm_model.zhigh) == (um_model.field, um_model.zlow, um_model.zhigh)
    assert nm_model.field == (kdb.Box(-2000, -2000, 5000, 4000) if declared_domain
                              else kdb.Box(-8000, -8000, 11000, 10000))
    assert [(p.name, p.zlow, p.zhigh, p.material, p.excitation) for p in nm_model.prisms] == \
           [(p.name, p.zlow, p.zhigh, p.material, p.excitation) for p in um_model.prisms]
    assert all((a.region ^ b.region).is_empty() for a, b in zip(nm_model.prisms, um_model.prisms))
    assert geometry_perimeter(nm_model) == 10


def test_field_margin_is_ignored_for_a_declared_domain(scene: PEX25DScene):
    # two_nets.pex25d declares DOMAIN_MARGIN 2 µm
    assert build_model(scene, 100.0).field == kdb.Box(-2000, -2000, 5000, 4000)


BOX_FIELD = 5000 * 4500


def test_domain_box_below_the_ground_plane(scene_path: Path, tmp_path: Path):
    # Field x -1000..4000, y -1500..3000, z -1000..3000; the ground plane spans z -400..0
    text = scene_path.read_text(encoding='utf-8')
    assert 'DOMAIN_MARGIN X 2.0 Y 2.0 Z 1.0' in text
    path = tmp_path / 'domain_box.pex25d'
    path.write_text(text.replace('DOMAIN_MARGIN X 2.0 Y 2.0 Z 1.0',
                                 'DOMAIN_BOX LL -1.0 -1.5 -1.0 UR 4.0 3.0 3.0'), encoding='utf-8')
    scene = pex25d.resolve(pex25d.read(str(path)))
    assert pex25d.validate(scene).num_errors == 0
    assert scene.domain.origin == pex25d_scene_pb2.ResolvedDomain.ORIGIN_DOMAIN_BOX

    model = build_model(scene, 100.0)  # the field margin does not apply to a declared domain
    assert model.field == kdb.Box(-1000, -1500, 4000, 3000)
    assert (model.zlow, model.zhigh) == (-1000, 3000)
    found = volumes(model)
    assert sum(found.values()) == BOX_FIELD * 4000
    assert found['excitation 0'] == BOX_FIELD * 400
    assert found['fox'] == BOX_FIELD * 1000
    # air below the ground plane (z -1000..-400) and above ild (2000..3000) minus met2 of A and F
    assert found['air'] == BOX_FIELD * (600 + 1000) - 2 * 500_000 * 400
    # The background under the ground plane only touches its bottom face, so it adds no sidewall;
    # it is air_1, which moves the air beside met2 to air_2
    expected = [(c, 'air_2' if d == 'air_1' else d) for c, d in SIDE_CONTACTS]
    assert side_contacts(model) == expected
    # The domain has no effect on the sidewall mesh size
    assert geometry_perimeter(model) == 10


def test_domain_box_never_cuts_a_solid(scene_path: Path, tmp_path: Path):
    # imd, the band from the bottom of met2 (z 2000) to that of met3 (3500), reaches 500 above the
    # box top (3000). The model encloses it, as the Gmsh export does, instead of cutting it off.
    text = scene_path.read_text(encoding='utf-8')
    for old, new in [('METAL met2 Z_OFFSETS 2.0 2.4\n', 'METAL met2 Z_OFFSETS 2.0 2.4\nMETAL met3 Z_OFFSETS 3.5 3.9\n'),
                     ('BETWEEN met1 met2\n', 'BETWEEN met1 met2\n'
                      'DIELECTRIC_SIMPLE imd WRAPS ild PERMITTIVITY 3.0 BETWEEN met2 met3\n'),
                     ('DOMAIN_MARGIN X 2.0 Y 2.0 Z 1.0', 'DOMAIN_BOX LL -1.0 -1.5 -1.0 UR 4.0 3.0 3.0')]:
        assert text.count(old) == 1
        text = text.replace(old, new)
    path = tmp_path / 'band_above_domain_box.pex25d'
    path.write_text(text, encoding='utf-8')
    scene = pex25d.resolve(pex25d.read(str(path)))
    assert pex25d.validate(scene).num_errors == 0

    model = build_model(scene)
    assert (model.zlow, model.zhigh) == (-1000, 3500)
    found = volumes(model)
    assert sum(found.values()) == BOX_FIELD * 4500
    assert found['imd'] == BOX_FIELD * 1500 - 2 * 500_000 * 400   # minus met2 of A and F
    assert found['air'] == BOX_FIELD * 600                          # only below the ground plane


def test_sliver_that_the_grid_rounds_away_has_no_layer(scene_path: Path):
    # The contact G of the ground net lies on the ground plane, but for its corner (428, 6), which
    # reaches 0.0013 nm into the cutout below the sloped edge from (0, 7) to (3000, 0). KPEX keeps
    # that sliver as a prism without a grid cross-section, and a GDS layer could not hold it.
    text = scene_path.read_text(encoding='utf-8')
    for old, new in [('GROUND_PLANE subs Z_OFFSETS -0.4 0.0\n',
                      'GROUND_PLANE subs NET gnd Z_OFFSETS -0.4 0.0\n'
                      'GROUND_CUTOUT subs OUTER 0 0 3.0 0 0 0.007\nMETAL gc Z_OFFSETS -0.4 0.0\n'),
                     ('CONDUCTOR F FLOATING\n', 'CONDUCTOR F FLOATING\nCONDUCTOR G gnd\n'),
                     ('BOX CONDUCTOR F LAYER met2 LL 2.0 1.5 UR 3.0 2.0\n',
                      'BOX CONDUCTOR F LAYER met2 LL 2.0 1.5 UR 3.0 2.0\n'
                      'BOX CONDUCTOR G LAYER gc LL 0.428 0.006 UR 1.0 0.1\n')]:
        assert text.count(old) == 1
        text = text.replace(old, new)
    scene = pex25d.resolve(pex25d.read_text(text.encode('utf-8')))
    assert pex25d.validate(scene).num_errors == 0
    (contact,) = [s for s in occupied_scene_solids(scene, field_margin_um=8.0).solids
                  if s.solid.kind is SolidKind.CONDUCTOR and s.solid.conductor_region.layer == 'gc']
    (sliver,) = contact.prisms
    assert sliver.region.is_empty() and not sliver.footprint.is_empty()

    model = build_model(scene)
    assert [p.name for p in model.prisms if p.region.is_empty()] == []
    assert [p.name for p in model.prisms if p.name.startswith('gc')] == []
    assert [(e.number, e.solver_name) for e in model.excitations] == [
        (0, 'gnd'), (1, 'neta'), (2, 'netb'), (3, 'F')]


def material_at(model: SimulationModel, x: int, y: int, z: int) -> str:
    """The material of the one prism containing the grid square at (x, y) at height z."""
    square = kdb.Region(kdb.Box(x, y, x + 1, y + 1))
    (material,) = [p.material for p in model.prisms
                   if p.zlow <= z < p.zhigh and not (p.region & square).is_empty()]
    return material


def test_planarizing_film_reaches_its_field_top_beside_its_root(scene: PEX25DScene):
    # lint 800 thick on the field (z 1000..1800) is higher than over met1 (1400 + 100). Beside met1,
    # within the 100 it grows, it reaches its field top as well; the occupancy rule must not leave a
    # notch there for ild. x 1050 is 50 beside A's met1 (x 0..1000).
    next(d for d in scene.dielectrics if d.name == 'lint').thickness_on_field = 800
    model = build_model(scene)
    assert material_at(model, 1050, 250, 1499) == 'lint'   # below the top over met1
    assert material_at(model, 1050, 250, 1700) == 'lint'   # between that and the field top
    assert material_at(model, 1050, 250, 1799) == 'lint'
    assert material_at(model, 1050, 250, 1800) == 'ild'    # above the field top
    assert material_at(model, 1500, 250, 1799) == 'lint'   # on the field
    assert material_at(model, 500, 250, 1450) == 'lint'    # over met1
    assert material_at(model, 500, 250, 1500) == 'cap'     # above lint over met1
    assert sum(volumes(model).values()) == FIELD * 3800


def test_names_are_unique_identifiers(scene: PEX25DScene):
    scene.background.name = 'pec'               # reserved by KQCircuits
    next(d for d in scene.dielectrics if d.name == 'fox').name = 'met1-ground'
    model = build_model(scene)
    names = [p.name for p in model.prisms]
    assert len(set(names)) == len(names)
    assert all(name.isidentifier() for name in names)
    assert 'pec' not in model.permittivities and 'pec_2' in model.permittivities
    assert 'met1_ground' in model.permittivities


SIDE_CONTACTS = [
    # lint beside met1 in its field slab (z 1000..1050) and above it (1050..1400)
    ('met1_signal_1', 'lint_1'), ('met1_signal_1', 'lint_2'),
    # the via stub through lint (1400..1500), cap (1500..1600) and ild (1600..2000)
    ('via1_signal_1', 'lint_3'), ('via1_signal_1', 'cap_3'), ('via1_signal_1', 'ild_2'),
    ('met2_signal_1', 'air_1'),
    ('met1_signal_2', 'lint_1'), ('met1_signal_2', 'lint_2'),
    ('met2_signal_3', 'air_1'),
]


def test_side_contacts_of_two_nets(scene: PEX25DScene):
    # Left out, as they touch only from below or above: fox under the ground plane's top face
    # and under met1, lint_3 on met1, ild_2 under met2 and air_2 on met2.
    model = build_model(scene)
    assert side_contacts(model) == SIDE_CONTACTS


def test_geometry_perimeter_of_two_nets(scene: PEX25DScene):
    # The conductors, not the 7000 x 6000 domain
    model = build_model(scene)
    assert model.geometry == kdb.Box(0, 0, 3000, 2000)
    assert geometry_perimeter(model) == Fraction(2 * (3000 + 2000), 1000)


@pytest.mark.parametrize('margin_um', [0, 2, 8, 20])
def test_geometry_perimeter_does_not_depend_on_the_field_margin(scene: PEX25DScene, margin_um: float):
    # The ground plane spans the field, which grows with the margin; the conductors stay the same
    assert geometry_perimeter(build_model(without_domain(scene), margin_um)) == 10


def test_geometry_perimeter_includes_ground_cutouts(scene: PEX25DScene):
    opening = scene.ground_plane.cutouts.add()
    for x, y in [(-1000, -1000), (0, -1000), (0, 0), (-1000, 0)]:
        opening.polygon.outer.points.add(x=x, y=y)
    model = build_model(scene)
    assert model.geometry == kdb.Box(-1000, -1000, 3000, 2000)
    assert geometry_perimeter(model) == Fraction(2 * (4000 + 3000), 1000)


def test_geometry_perimeter_without_conductor_geometry_is_the_fields(scene: PEX25DScene):
    for conductor in scene.conductors:
        del conductor.regions[:]
    model = build_model(scene)
    assert model.geometry.empty()
    assert [e.number for e in model.excitations] == [0]
    assert side_contacts(model) == []
    assert geometry_perimeter(model) == Fraction(2 * (7000 + 6000), 1000)


def prism(name: str, box: kdb.Box, zlow: int, zhigh: int, material: str = 'ild') -> Prism:
    return Prism(name, kdb.Region(box), zlow, zhigh, material)


METAL = prism('m', kdb.Box(0, 0, 100, 100), 0, 10, 'pec')


@pytest.mark.parametrize('dielectric, touches', [
    pytest.param(prism('d', kdb.Box(100, 0, 200, 100), 0, 10), True, id='full-sidewall'),
    pytest.param(prism('d', kdb.Box(100, 50, 200, 300), 0, 10), True, id='part-of-an-edge'),
    pytest.param(prism('d', kdb.Box(100, 0, 200, 100), 9, 20), True, id='height-overlap-of-one'),
    pytest.param(prism('d', kdb.Box(100, 0, 200, 100), -5, 20), True, id='taller-than-the-metal'),
    pytest.param(Prism('d', kdb.Region(kdb.Box(-50, -50, 150, 150)) - METAL.region, 0, 10, 'ild'),
                 True, id='surrounding'),
    pytest.param(prism('d', kdb.Box(100, 0, 200, 100), 10, 20), False, id='edge-on-top-edge'),
    pytest.param(prism('d', kdb.Box(0, 0, 100, 100), 10, 20), False, id='on-top'),
    pytest.param(prism('d', kdb.Box(-50, -50, 150, 150), -10, 0), False, id='underneath'),
    pytest.param(prism('d', kdb.Box(100, 100, 200, 200), 0, 10), False, id='corner-line'),
    pytest.param(prism('d', kdb.Box(101, 0, 200, 100), 0, 10), False, id='gap-of-one'),
])
def test_touch_from_side_boundaries(dielectric: Prism, touches: bool):
    assert touch_from_side(METAL, dielectric) is touches
    assert touch_from_side(dielectric, METAL) is touches
