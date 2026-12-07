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

"""Exporter contract: discovery, written files, options, capabilities and the CLI."""

from __future__ import annotations

import ast
from collections import OrderedDict, defaultdict, namedtuple
import enum
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

import klayout.db as kdb
import pytest

if TYPE_CHECKING:
    from conftest import RunPython
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene

from kpex import pex25d
from kpex.plugin_api.v1 import ExportError, ExporterUnavailable, SceneCapability
from kpex_protobuf.kpex.pex25d import pex25d_capabilities_pb2
from klayout_pex_plugins.kqcircuits import KQCircuitsSceneExporter, create_exporter


def script_constants(script_path: Path) -> Dict[str, Any]:
    """The literal module-level constants of a generated script, read without importing KQCircuits."""
    constants = {}
    for node in ast.parse(script_path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                constants[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return constants


def mesh_size_entries(script_path: Path) -> Dict[str, str]:
    """``MESH_SIZE`` of a generated script, with the source text of each value."""
    for node in ast.parse(script_path.read_text(encoding='utf-8')).body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) \
                and node.targets[0].id == 'MESH_SIZE':
            return {ast.literal_eval(key): ast.unparse(value) for key, value in zip(node.value.keys, node.value.values)}
    raise AssertionError('MESH_SIZE missing')


TWO_NETS_SIDEWALLS = [
    'met1_signal_1&lint_1', 'met1_signal_1&lint_2', 'via1_signal_1&lint_3', 'via1_signal_1&cap_3',
    'via1_signal_1&ild_2', 'met2_signal_1&air_1', 'met1_signal_2&lint_1', 'met1_signal_2&lint_2',
    'met2_signal_3&air_1',
]


class Order(enum.IntEnum):
    SECOND = 2


class Micrometres(float):
    def __repr__(self) -> str:
        return f'Micrometres({float(self)})'


class Name(str):
    def __repr__(self) -> str:
        return f'Name({str(self)!r})'


SideMesh = namedtuple('SideMesh', 'size distance slope')

CYCLIC: List[Any] = []
CYCLIC.append(CYCLIC)


def test_registered_factory_is_loadable():
    entry_points = [point for point in metadata.entry_points(group='klayout_pex.exporters.v1')
                    if point.name == 'kqcircuits']
    assert len(entry_points) == 1
    assert entry_points[0].dist.name == 'kpex-plugin-kqcircuits'
    assert isinstance(entry_points[0].load()(), KQCircuitsSceneExporter)
    assert isinstance(create_exporter(), KQCircuitsSceneExporter)


@pytest.mark.parametrize('selector', [
    'kqcircuits', 'kpex-plugin-kqcircuits:kqcircuits',
])
def test_kpex_registry_loads_fresh_exporters(selector: str):
    registry = pex25d.exporter_registry()
    assert registry.get_info(selector).distribution == 'kpex-plugin-kqcircuits'
    first = registry.load(selector)
    assert isinstance(first, KQCircuitsSceneExporter)
    assert registry.load(selector) is not first


@pytest.mark.parametrize('prefix, expected_prefix', [('', 'KQCircuits_'), ('cell_', 'cell_')])
def test_export_writes_script_geometry_and_excitations(scene: PEX25DScene, tmp_path: Path,
                                                       prefix: str, expected_prefix: str):
    before_scene = scene.SerializeToString(deterministic=True)
    options = MappingProxyType({'solution': MappingProxyType({'p_element_order': 2})})
    destination = tmp_path / 'new dir'

    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(destination),
                          prefix=prefix, options=options)

    assert scene.SerializeToString(deterministic=True) == before_scene
    assert dict(options['solution']) == {'p_element_order': 2}
    assert [Path(p).name for p in paths] == [f'{expected_prefix}sim.py', f'{expected_prefix}geometry.gds',
                                             f'{expected_prefix}excitations.json']
    assert sorted(p.name for p in destination.iterdir()) == sorted(Path(p).name for p in paths)
    script = Path(paths[0])
    compile(script.read_text(encoding='utf-8'), str(script), 'exec')

    constants = script_constants(script)
    assert constants['NAME'] == 'two_nets'
    assert constants['DBU'] == 0.001
    assert constants['SOLUTION'] == {'p_element_order': 2}
    assert constants['WORKFLOW'] == {'run_klayout_gui': False}
    assert constants['EXCITATIONS'] == {0: 'subs', 1: 'neta', 2: 'netb', 3: 'F'}
    assert constants['MATERIALS'] == {'fox': {'permittivity': 3.9}, 'lint': {'permittivity': 7.3},
                                      'cap': {'permittivity': 5.0}, 'ild': {'permittivity': 4.1},
                                      'air': {'permittivity': 1.0}}
    assert f"HERE / '{expected_prefix}geometry.gds'" in script.read_text(encoding='utf-8')
    # The conductors span 3 x 2 µm, so s = 10 µm / 100; the 7 x 6 µm domain does not count
    assert constants['SIDE_MESH_SIZE'] == [0.1, 0.1, 0.5]
    assert mesh_size_entries(script) == {key: 'SIDE_MESH_SIZE' for key in TWO_NETS_SIDEWALLS}
    assert list(mesh_size_entries(script)) == TWO_NETS_SIDEWALLS
    assert '(10.0 µm)' in script.read_text(encoding='utf-8')
    assert "REQUIRED_KQCIRCUITS = '4.9.20'" in script.read_text(encoding='utf-8')

    excitations = json.loads(Path(paths[2]).read_text(encoding='utf-8'))
    assert excitations == {
        'schema_version': 1,
        'simulation': 'two_nets',
        'excitations': [
            {'excitation': 0, 'kind': 'net', 'name': 'subs', 'solver_name': 'subs'},
            {'excitation': 1, 'kind': 'net', 'name': 'neta', 'solver_name': 'neta'},
            {'excitation': 2, 'kind': 'net', 'name': 'netb', 'solver_name': 'netb'},
            {'excitation': 3, 'kind': 'floating-body', 'name': 'F', 'solver_name': 'F'},
        ]}


def test_scene_in_nanometres_exports_the_same_script(scene_path: Path, tmp_path: Path):
    # The same scene in µm and in nm: DBU, layer heights in µm and the sidewall mesh size agree
    constants = []
    for name in ('two_nets.pex25d', 'two_nets_nm.pex25d'):
        scene = pex25d.resolve(pex25d.read(str(scene_path.with_name(name))))
        paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path / name))
        constants.append(script_constants(Path(paths[0])))
    um, nm = constants
    assert nm['DBU'] == 0.001
    assert nm['SIDE_MESH_SIZE'] == [0.1, 0.1, 0.5]
    assert nm == um


def test_gds_layers_match_the_layer_table(scene: PEX25DScene, tmp_path: Path):
    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path))
    layers = script_constants(Path(paths[0]))['LAYERS']
    layout = kdb.Layout()
    layout.read(paths[1])
    assert layout.dbu == pytest.approx(0.001)
    (cell,) = layout.top_cells()
    assert {(info.layer, info.datatype) for info in layout.layer_infos()} == {row[0] for row in layers}
    assert len({row[1] for row in layers}) == len(layers)

    def region(name: str) -> kdb.Region:
        (gds_layer,) = [row[0] for row in layers if row[1] == name]
        return kdb.Region(cell.begin_shapes_rec(layout.layer(*gds_layer))).merged()

    # Hand-placed conductors of two_nets.pex25d, in grid units
    assert (region('met1_signal_1') ^ kdb.Region(kdb.Box(0, 0, 1000, 500))).is_empty()
    assert (region('via1_signal_1') ^ kdb.Region(kdb.Box(200, 100, 400, 300))).is_empty()
    assert (region('met2_signal_3') ^ kdb.Region(kdb.Box(2000, 1500, 3000, 2000))).is_empty()
    assert (region('subs_ground') ^ kdb.Region(kdb.Box(-2000, -2000, 5000, 4000))).is_empty()
    rows = {row[1]: row[2:] for row in layers}
    assert rows['subs_ground'] == (-0.4, 0.0, 'pec', 0)
    assert rows['met1_signal_2'] == (1.0, 1.4, 'pec', 2)
    assert rows['via1_signal_1'] == (1.4, 2.0, 'pec', 1)
    assert rows['fox'] == (0.0, 1.0, 'fox', None)


def test_cli_exports(scene_path: Path, tmp_path: Path, run_python: RunPython):
    destination = tmp_path / 'out'
    result = run_python([
        '-m', 'kpex.pex25d', 'export', str(scene_path), '--to', 'kqcircuits',
        '--out-dir', str(destination), '--option', 'solution={"mesh_size": {"global_max": 0.5}}',
    ])
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert 'Traceback' not in output
    constants = script_constants(destination / 'KQCircuits_sim.py')
    assert constants['SOLUTION'] == {'mesh_size': {'global_max': 0.5}}


@pytest.mark.parametrize('flags, field', [
    pytest.param([], (-8000, -8000, 11000, 10000), id='default'),
    pytest.param(['--field-margin', '1'], (-1000, -1000, 4000, 3000), id='field-margin-flag'),
    pytest.param(['--option', 'field_margin_um=0'], (0, 0, 3000, 2000), id='option'),
])
def test_cli_exports_a_scene_without_domain(scene_path: Path, tmp_path: Path, run_python: RunPython,
                                           flags: List[str], field: Tuple[int, int, int, int]):
    # The conductors of two_nets.pex25d span x 0..3000 and y 0..2000 grid units
    unbounded = tmp_path / 'unbounded.pex25d'
    unbounded.write_text(''.join(line for line in scene_path.read_text(encoding='utf-8').splitlines(True)
                                 if not line.startswith('DOMAIN_MARGIN')), encoding='utf-8')
    destination = tmp_path / 'out'
    result = run_python(['-m', 'kpex.pex25d', 'export', str(unbounded), '--to', 'kqcircuits',
                         '--out-dir', str(destination), *flags])
    assert result.returncode == 0, result.stdout + result.stderr
    layout = kdb.Layout()
    layout.read(str(destination / 'KQCircuits_geometry.gds'))
    (cell,) = layout.top_cells()
    assert cell.bbox() == kdb.Box(*field)
    # The sidewall mesh follows the conductors, not the margin around them
    assert script_constants(destination / 'KQCircuits_sim.py')['SIDE_MESH_SIZE'] == [0.1, 0.1, 0.5]


@pytest.mark.parametrize('options, message', [
    pytest.param({'mesh': {}}, 'Unknown options for .kqcircuits.: mesh', id='unknown-option'),
    pytest.param({'solution': 3}, "'solution' must be a mapping", id='not-a-mapping'),
    pytest.param({'workflow': {'run elmer': False}}, 'Python identifiers', id='key-not-identifier'),
    pytest.param({'solution': {'percent_error': float('nan')}}, 'must be finite', id='nan'),
    pytest.param({'solution': {'mesh_size': {1: 2.0}}}, 'keys must be strings', id='non-string-key'),
    pytest.param({'solution': {'mesh_size': object()}}, 'must be a number', id='not-a-literal'),
    pytest.param({'solution': {'mesh_size': 0.1}}, 'mesh_size must be a mapping', id='mesh-size-not-a-mapping'),
    pytest.param({'field_margin_um': -0.001}, 'non-negative', id='negative-field-margin'),
    pytest.param({'field_margin_um': float('inf')}, 'finite', id='infinite-field-margin'),
    pytest.param({'field_margin_um': '8'}, 'must be a number', id='field-margin-text'),
    pytest.param({'field_margin_um': True}, 'must be a number', id='field-margin-bool'),
    # Nested and subclassed values are checked like plain ones, at any depth
    pytest.param({'solution': {'mesh_size': {'a&b': (0.1, float('nan'))}}}, 'must be finite', id='nan-in-tuple'),
    pytest.param({'solution': {'percent_error': Micrometres('inf')}}, 'must be finite', id='infinite-float-subclass'),
    pytest.param({'solution': {'mesh_size': {'a&b': {0.1, 0.2}}}}, 'must be a number', id='set'),
    pytest.param({'workflow': {'python_executable': b'python'}}, 'must be a number', id='bytes'),
    pytest.param({'workflow': {'sbatch_parameters': CYCLIC}}, 'contains itself', id='cyclic'),
])
def test_invalid_options_are_rejected_without_side_effects(scene: PEX25DScene, export_destination: Path,
                                                           options: Dict[str, Any], message: str):
    before_scene = scene.SerializeToString(deterministic=True)
    with pytest.raises(ExportError, match=message):
        pex25d.export(scene, target='kqcircuits', output_dir_path=str(export_destination), options=options)
    assert scene.SerializeToString(deterministic=True) == before_scene


@pytest.mark.parametrize('solution, expected', [
    # Containers whose repr is a constructor call: written as their plain built-in form,
    # tuples stay tuples
    pytest.param({'mesh_size': defaultdict(float, {'global_max': 1.0})},
                 {'mesh_size': {'global_max': 1.0}}, id='defaultdict'),
    pytest.param({'mesh_size': MappingProxyType({'global_max': 1.0})},
                 {'mesh_size': {'global_max': 1.0}}, id='mapping-proxy'),
    pytest.param(OrderedDict(mesh_size=OrderedDict(global_max=1.0)), {'mesh_size': {'global_max': 1.0}},
                 id='ordered-dict'),
    pytest.param({'mesh_size': {'met1&air': SideMesh(0.1, 0.2, 0.5)}},
                 {'mesh_size': {'met1&air': (0.1, 0.2, 0.5)}}, id='named-tuple'),
    pytest.param({'mesh_size': {'met1&air': [SideMesh(0.1, 0.2, 0.5)]}},
                 {'mesh_size': {'met1&air': [(0.1, 0.2, 0.5)]}}, id='named-tuple-in-list'),
    # Primitive subclasses with a repr of their own: written as their base value, also as keys
    pytest.param({'p_element_order': Order.SECOND}, {'p_element_order': 2}, id='int-enum'),
    pytest.param({'percent_error': Micrometres(0.005)}, {'percent_error': 0.005}, id='float-subclass'),
    pytest.param({'tool': Name('capacitance')}, {'tool': 'capacitance'}, id='str-subclass'),
    pytest.param({'mesh_size': {Name('global_max'): 1.0}}, {'mesh_size': {'global_max': 1.0}},
                 id='str-subclass-key'),
])
def test_option_values_are_written_as_plain_literals(scene: PEX25DScene, tmp_path: Path,
                                                     solution: Dict[str, Any], expected: Dict[str, Any]):
    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path), options={'solution': solution})
    script = Path(paths[0])
    compile(script.read_text(encoding='utf-8'), str(script), 'exec')
    constants = script_constants(script)
    assert 'SOLUTION' in constants, 'the option is no Python literal in the script'
    assert constants['SOLUTION'] == expected


def test_conductor_with_empty_geometry_gets_no_excitation(scene_path: Path, tmp_path: Path):
    # B is a box of zero width: valid, but without geometry. Row and column n of the capacitance
    # matrix must still belong to excitation n, so F, which follows B, becomes excitation 2.
    text = scene_path.read_text(encoding='utf-8')
    polygon = 'POLYGON CONDUCTOR B LAYER met1 OUTER 2.0 0.0 3.0 0.0 3.0 1.0 2.0 1.0'
    assert polygon in text
    path = tmp_path / 'empty_b.pex25d'
    path.write_text(text.replace(polygon, 'BOX CONDUCTOR B LAYER met1 LL 2.0 0.0 UR 2.0 1.0'), encoding='utf-8')
    scene = pex25d.resolve(pex25d.read(str(path)))
    assert pex25d.validate(scene).num_errors == 0

    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path / 'out'))

    constants = script_constants(Path(paths[0]))
    assert constants['EXCITATIONS'] == {0: 'subs', 1: 'neta', 2: 'F'}
    assert {row[5] for row in constants['LAYERS'] if row[5] is not None} == {0, 1, 2}
    rows = {row[1]: row[2:] for row in constants['LAYERS']}
    assert rows['met2_signal_2'] == (2.0, 2.4, 'pec', 2)
    excitations = json.loads(Path(paths[2]).read_text(encoding='utf-8'))['excitations']
    assert [(e['excitation'], e['name']) for e in excitations] == [(0, 'subs'), (1, 'neta'), (2, 'F')]


def test_scene_without_ground_plane_is_rejected_without_side_effects(scene: PEX25DScene,
                                                                     export_destination: Path):
    scene.ClearField('ground_plane')
    with pytest.raises(ExportError, match='no ground plane'):
        KQCircuitsSceneExporter().export(scene, output_dir_path=str(export_destination))


def test_supported_capabilities():
    assert KQCircuitsSceneExporter.supported_capabilities() == frozenset({
        SceneCapability.GROUND_CUTOUTS, SceneCapability.ELECTRICAL_IDENTITY})


def test_capacitance_accounting_is_rejected_without_side_effects(
        scene: PEX25DScene, export_destination: Path, tmp_path: Path, run_python: RunPython):
    # The scene is physically valid; rejection must name the missing semantics.
    scene.required_capabilities.append(pex25d_capabilities_pb2.REQUIRED_CAPABILITY_CAPACITANCE_ACCOUNTING)
    scene.capacitance_accounting.excluded_substrate_nets.append('neta')
    report = pex25d.validate(scene)
    assert report.num_errors == 0, report.diagnostics
    before_scene = scene.SerializeToString(deterministic=True)
    options = MappingProxyType({})
    with pytest.raises(ExportError, match='does not support required scene capabilities') as error:
        pex25d.export(scene, target='kqcircuits', output_dir_path=str(export_destination), options=options)
    assert SceneCapability.CAPACITANCE_ACCOUNTING.value in str(error.value)
    assert scene.SerializeToString(deterministic=True) == before_scene

    artifact = tmp_path / 'input.pex25d.scene.pb'
    artifact.write_bytes(before_scene)
    result = run_python([
        '-m', 'kpex.pex25d', 'export', str(artifact),
        '--to', 'kqcircuits', '--out-dir', str(export_destination),
    ])
    output = result.stdout + result.stderr
    assert result.returncode == 2, output
    # Rich may insert its source-location column between wrapped message lines.
    assert 'required scene capabilities:' in output, output
    assert SceneCapability.CAPACITANCE_ACCOUNTING.value in output, output
    assert 'Traceback' not in output, output
    assert artifact.read_bytes() == before_scene


def test_electrical_identity_names_the_ground_net_and_floating_collisions(scene: PEX25DScene, tmp_path: Path):
    # Conductor B joins the ground net, and conductor A's net collides with floating conductor F.
    scene.ground_plane.net = 'VSS'
    next(c for c in scene.conductors if c.name == 'B').net = 'VSS'
    next(c for c in scene.conductors if c.name == 'A').net = 'F'
    assert pex25d.validate(scene).num_errors == 0

    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path))

    excitations = json.loads(Path(paths[2]).read_text(encoding='utf-8'))['excitations']
    assert excitations == [
        {'excitation': 0, 'kind': 'net', 'name': 'VSS', 'solver_name': 'VSS'},
        {'excitation': 1, 'kind': 'net', 'name': 'F', 'solver_name': 'F'},
        {'excitation': 2, 'kind': 'floating-body', 'name': 'F', 'solver_name': 'FLOATING:F'},
    ]
    rows = {row[1]: row[2:] for row in script_constants(Path(paths[0]))['LAYERS']}
    assert rows['met1_ground'] == (1.0, 1.4, 'pec', 0)
    assert rows['met2_signal_2'] == (2.0, 2.4, 'pec', 2)


@pytest.mark.parametrize('blocked, message', [
    pytest.param('klayout.db', "needs the KLayout Python package 'klayout'", id='klayout'),
    pytest.param('kpex_protobuf.kpex.pex25d', "cannot import 'kpex_protobuf.kpex.pex25d'", id='protobuf'),
    pytest.param('kpex.plugin_api.v1', "cannot import 'kpex.plugin_api.v1'", id='plugin-api'),
])
def test_missing_module_is_named(scene: PEX25DScene, export_destination: Path, monkeypatch: pytest.MonkeyPatch,
                                 blocked: str, message: str):
    # A None entry in sys.modules makes the import fail as if the module were not installed;
    # the model is imported again, as on first use
    for module in ('klayout_pex_plugins.kqcircuits.model', 'klayout_pex_plugins.kqcircuits.script'):
        monkeypatch.delitem(sys.modules, module, raising=False)
    monkeypatch.setitem(sys.modules, blocked, None)
    with pytest.raises(ExporterUnavailable, match=message) as error:
        KQCircuitsSceneExporter().export(scene, output_dir_path=str(export_destination))
    if blocked != 'klayout.db':
        assert 'KLayout' not in str(error.value)


def test_discovery_and_factory_do_not_load_optional_backends(run_python: RunPython):
    # A fresh interpreter avoids passing only because geometry modules were
    # already imported by another test. Block imports even when installed.
    result = run_python(['-c', """
import importlib.abc
import sys

class NoBackends(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {
                'klayout', 'pya', 'gmsh', 'kqcircuits', 'kpex_protobuf'}:
            raise AssertionError('Unexpected optional import: ' + fullname)

sys.meta_path.insert(0, NoBackends())
from kpex.pex25d import exporter_registry
registry = exporter_registry()
assert registry.get_info('kqcircuits').name == 'kqcircuits'
assert callable(registry.load('kqcircuits').export)
assert callable(registry.load('fastercap').export)
"""])
    assert result.returncode == 0, result.stderr


def test_namespace_does_not_hide_another_plugin(tmp_path: Path, run_python: RunPython):
    # Install a peer on a distinct import root, just as independently installed
    # distributions can contribute to the same implicit namespace.
    peer_root = tmp_path / 'other distribution'
    peer_package = peer_root / 'klayout_pex_plugins' / 'fixture_peer'
    peer_package.mkdir(parents=True)
    (peer_package / '__init__.py').write_text('IDENTITY = "independent plugin"\n', encoding='utf-8')
    result = run_python(['-c', """
import sys
sys.path.insert(0, sys.argv[1])
import klayout_pex_plugins
from klayout_pex_plugins.kqcircuits import create_exporter
from klayout_pex_plugins.fixture_peer import IDENTITY
assert klayout_pex_plugins.__file__ is None
assert IDENTITY == 'independent plugin'
assert callable(create_exporter().export)
""", str(peer_root)])
    assert result.returncode == 0, result.stderr


STAND_IN_GDS_SIMULATION = '''\
class GdsSimulation:
    """Loads the GDS, calls build and records the inserted layers."""

    def __init__(self, layout, input_gds, **kwargs):
        layout.read(input_gds)
        self.layout, self.cell, self.layers = layout, layout.top_cells()[0], {}
        self.build()

    def insert_layer(self, name, region, bottom, top, **params):
        self.layers[name] = dict(bottom=bottom, top=top, **params)
'''

STAND_IN_ELMER_EXPORT = '''\
import json
import os


def export_elmer(simulations, path, script_folder="scripts", file_prefix="simulation", script_file="run.py",
                 workflow=None, skip_errors=False, post_process=None, **solution_params):
    """Records its arguments; the released function takes the workflow as a dictionary."""
    ((simulation, solution),) = simulations
    record = dict(workflow_type=type(workflow).__name__, workflow=workflow, solution=solution.params,
                  layers=simulation.layers, files_before=sorted(os.listdir(path)))
    (path / "export.json").write_text(json.dumps(record), encoding="utf-8")
    return path / f"{file_prefix}.sh"
'''

STAND_IN_ELMER_SOLUTION = '''\
class ElmerCapacitanceSolution:
    def __init__(self, **params):
        self.params = params
'''

KQCIRCUITS_4_9_20_MODULES = {
    'pya_resolver.py': 'import klayout.db as pya\n',
    'simulations/gds_simulation.py': STAND_IN_GDS_SIMULATION,
    'simulations/export/elmer/elmer_export.py': STAND_IN_ELMER_EXPORT,
    'simulations/export/elmer/elmer_solution.py': STAND_IN_ELMER_SOLUTION,
}
"""The modules of the KQCircuits 4.9.20 release that the script imports, as stand-ins."""

RUN_WITH_STAND_IN = 'import runpy, sys; sys.path.insert(0, sys.argv[1]); runpy.run_path(sys.argv[2], run_name="__main__")'


def kqcircuits_stand_in(root: Path, version: str, modules: Dict[str, str]) -> Path:
    """A ``kqcircuits`` distribution of ``version`` with only ``modules``, importable from ``root``."""
    package = root / 'kqcircuits'
    for name, source in modules.items():
        (package / name).parent.mkdir(parents=True, exist_ok=True)
        (package / name).write_text(source, encoding='utf-8')
    for directory in [package, *(path for path in package.rglob('*') if path.is_dir())]:
        (directory / '__init__.py').touch()
    dist_info = root / f'kqcircuits-{version}.dist-info'
    dist_info.mkdir()
    (dist_info / 'METADATA').write_text(f'Metadata-Version: 2.1\nName: kqcircuits\nVersion: {version}\n',
                                        encoding='utf-8')
    return root


def test_script_exports_with_the_released_kqcircuits_api(scene: PEX25DScene, tmp_path: Path, run_python: RunPython):
    # KQCircuits 4.9.20 has GdsSimulation but no ElmerWorkflow: export_elmer takes the workflow as a dictionary
    options = {'solution': {'p_element_order': 2}, 'workflow': {'elmer_n_processes': 2}}
    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path / 'out'), options=options)
    stale = tmp_path / 'out' / 'KQCircuits_elmer' / 'two_nets.gds'
    stale.parent.mkdir()
    stale.write_text('stale geometry of an earlier export', encoding='utf-8')
    stand_in = kqcircuits_stand_in(tmp_path / 'kqcircuits-4.9.20', '4.9.20', KQCIRCUITS_4_9_20_MODULES)

    result = run_python(['-c', RUN_WITH_STAND_IN, str(stand_in), paths[0]])

    assert result.returncode == 0, result.stdout + result.stderr
    record = json.loads((stale.parent / 'export.json').read_text(encoding='utf-8'))
    assert record['workflow_type'] == 'dict'
    assert record['workflow'] == {'run_klayout_gui': False, 'elmer_n_processes': 2}
    assert record['solution']['p_element_order'] == 2
    assert record['files_before'] == []  # the earlier export is removed first
    rows = {row[1]: row for row in script_constants(Path(paths[0]))['LAYERS']}
    assert {name: (layer['bottom'], layer['top'], layer['material'], layer.get('excitation'))
            for name, layer in record['layers'].items()} == {name: row[2:] for name, row in rows.items()}


@pytest.mark.parametrize('version, modules, message', [
    # 4.9.19 is the last release without GdsSimulation
    pytest.param('4.9.19', {name: source for name, source in KQCIRCUITS_4_9_20_MODULES.items()
                            if name != 'simulations/gds_simulation.py'},
                 'needs KQCircuits 4.9.20 or later, with GdsSimulation, but this Python has KQCircuits 4.9.19',
                 id='before-gds-simulation'),
    # A dependency missing from KQCircuits is reported as such, not as an old KQCircuits
    pytest.param('4.9.20', {**KQCIRCUITS_4_9_20_MODULES, 'pya_resolver.py': 'import missing_kqcircuits_dependency\n'},
                 "No module named 'missing_kqcircuits_dependency'", id='missing-dependency'),
])
def test_script_reports_an_unusable_kqcircuits(scene: PEX25DScene, tmp_path: Path, run_python: RunPython,
                                               version: str, modules: Dict[str, str], message: str):
    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path / 'out'))
    stand_in = kqcircuits_stand_in(tmp_path / f'kqcircuits-{version}', version, modules)

    result = run_python(['-c', RUN_WITH_STAND_IN, str(stand_in), paths[0]])

    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stderr, result.stderr
    assert not (tmp_path / 'out' / 'KQCircuits_elmer').exists()


KQCIRCUITS_PYTHON = os.environ.get('KQCIRCUITS_PYTHON', '')


@pytest.mark.skipif(not KQCIRCUITS_PYTHON, reason='set KQCIRCUITS_PYTHON to a Python with KQCircuits')
def test_kqcircuits_exports_the_generated_simulation(scene: PEX25DScene, tmp_path: Path):
    options = {'solution': {'mesh_size': {'met2_signal_1&air_1': 0.1, 'global_max': 2.0}}}
    paths = pex25d.export(scene, target='kqcircuits', output_dir_path=str(tmp_path), options=options)
    stale = tmp_path / 'KQCircuits_elmer' / 'two_nets.gds'
    stale.parent.mkdir()
    stale.write_text('stale geometry of an earlier export', encoding='utf-8')
    result = subprocess.run([shutil.which(KQCIRCUITS_PYTHON) or KQCIRCUITS_PYTHON, paths[0]], cwd=tmp_path,
                            capture_output=True, text=True, encoding='utf-8', timeout=300, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    exported_layout = kdb.Layout()
    exported_layout.read(str(stale))  # a GDS again, written by this run
    assert 'WARNING' not in result.stdout + result.stderr, result.stdout + result.stderr
    exported = json.loads((tmp_path / 'KQCircuits_elmer' / 'two_nets.json').read_text(encoding='utf-8'))
    rows = {row[1]: row for row in script_constants(Path(paths[0]))['LAYERS']}
    assert set(exported['layers']) == set(rows)
    for name, (_, _, bottom, top, material, excitation) in rows.items():
        layer = exported['layers'][name]
        assert layer['material'] == material
        assert layer['z'] == pytest.approx(bottom)
        assert layer['thickness'] == pytest.approx(top - bottom)
        assert layer.get('excitation') == excitation
    assert exported['material_dict'] == script_constants(Path(paths[0]))['MATERIALS']
    # The generated sidewall refinement, with the option's entries added and taking precedence
    mesh_size = {key: [0.1, 0.1, 0.5] for key in TWO_NETS_SIDEWALLS}
    mesh_size.update({'met2_signal_1&air_1': 0.1, 'global_max': 2.0})
    assert exported['mesh_size'] == mesh_size
