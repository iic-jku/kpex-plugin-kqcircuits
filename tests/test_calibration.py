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

"""Cheap backend contracts use independent networks, not repeated native meshing."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
from typing import Tuple

import pytest
from google.protobuf.any_pb2 import Any

from kpex.plugin_api.v1.calibration import CalibrationError
from kpex.plugin_api.v1.field_solver import FieldSolverError
from kpex.plugin_api.v1.artifacts import read_message, write_message, artifact_reference
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunManifest
from kpex_protobuf.kpex.result.solver_run_pb2 import SolverRunCase, SolverRunCaseResult, SolverRunCheckpoint
from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis, CalibrationRefinementLevel
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import CapacitanceDerivation as Derivation
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverArtifactRole as Role, SolverIdentity
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from klayout_pex_plugins.kqcircuits.options import KQCircuitsSolveOptions, controls_message, options_message, options_from_message
from klayout_pex_plugins.kqcircuits.protobuf.calibration_pb2 import CalibrationInput, CalibrationStatistics, CalibrationControls
from klayout_pex_plugins.kqcircuits.field_solver import KQCircuitsBackend
from klayout_pex_plugins.kqcircuits.execution import prepared_conductor_ids
from klayout_pex_plugins.kqcircuits.results import read_matrix


@pytest.fixture
def evidence(tmp_path: Path):
    directory = tmp_path / 'cases/example/inputs/Calibration_elmer'
    mesh = directory / 'experiment'
    mesh.mkdir(parents=True)
    mesh_paths = []
    for filename in ('mesh.header', 'mesh.nodes', 'mesh.elements', 'mesh.boundary', 'mesh.names', 'entities.sif'):
        path = mesh / filename
        path.write_text('4 1 4\n2\n504 1\n303 4\n' if filename == 'mesh.header' else 'mesh input\n', encoding='utf-8')
        mesh_paths.append(path)
    primary = directory / 'run.sif'
    primary.write_text('INCLUDE experiment/mesh.names\nHeader\n  Mesh DB "." "experiment"\nEnd\nSimulation\n  Max Output Level = 10\n  Coordinate Scaling = 1e-6\nEnd\nSolver 1\n  Procedure = "StatElecSolveVec" "StatElecSolver"\n  Calculate Capacitance Matrix = True\n  Constraint Modes Matrix Symmetric = False\n  Capacitance Matrix Filename = ../../postpro/capacitance.dat\n  Linear System Convergence Tolerance = 1e-8\n  Linear System Max Iterations = Integer 500\n  Linear System Abort Not Converged = Logical True\n  $pn=2\nEnd\nBoundary Condition 1\n  Target Boundaries(1) = $ excitation_0_boundary\n  Capacitance Body = 3\nEnd\nBoundary Condition 2\n  Target Boundaries(1) = $ excitation_1_boundary\n  Capacitance Body = 1\nEnd\nBoundary Condition 3\n  Target Boundaries(1) = $ excitation_2_boundary\n  Capacitance Body = 2\nEnd\n', encoding='utf-8')
    receipt = CalibrationInput(controls=controls_message(options_message(KQCircuitsSolveOptions()).solver_controls),
                               mesh_statistics=CalibrationStatistics(mesh_nodes=4, mesh_tetrahedra=1),
                               mesh_directory='experiment', kqcircuits_version='4.9.20', gmsh_version='4.12.1')
    for number, name, boundary in ((1, 'A', 1), (2, 'B', 2), (3, 'subs', 0)):
        receipt.terminals.add(index=number, conductor_id=name, boundary_name=f'excitation_{boundary}_boundary')
    receipt_path = write_message(directory / 'calibration-input.pb.json', receipt)
    postpro = tmp_path / 'cases/example/postpro'
    postpro.mkdir()
    matrix = postpro / 'capacitance.dat'
    # Independent network: A--B 2 fF, A--subs 1 fF, B--subs 3 fF.
    matrix.write_text('0 2D-15 1e-15\n2e-15 0 3e-15\n1e-15 3e-15 0\n', encoding='utf-8')
    log = tmp_path / 'cases/example/solver.log'
    log.write_text('MAIN: Version: 26.2-test (Rev: test)\n' + ''.join(
        f'ConstraintModesDriver: Mode {index} computed, doing some postprocessing\n' for index in (1, 2, 3))
        + 'MAIN: *** Elmer Solver: ALL DONE ***\n', encoding='utf-8')
    case = SolverRunCase(case_id='example', primary_input_path=primary.relative_to(tmp_path).as_posix(),
                              log_path=log.relative_to(tmp_path).as_posix())
    case.inputs.extend(artifact_reference(path, tmp_path) for path in (primary, receipt_path, *mesh_paths))
    ref = artifact_reference(matrix, tmp_path)
    case.outputs.add(path=ref.path, role=Role.NUMERICAL_REPORT, required=True)
    checkpoint = SolverRunCheckpoint(case_id='example', log=artifact_reference(log, tmp_path))
    checkpoint.outputs.add(artifact=ref, role=Role.NUMERICAL_REPORT)
    pattern = CalibrationCase(id='example')
    pattern.measurement.conductor_order.extend(['A', 'B'])
    pattern.measurement.reference.profile = 'subs'
    return tmp_path, case, checkpoint, pattern


CONDUCTORS = ('A', 'B', 'subs')


def collect(evidence, conductor_ids: Tuple[str, ...] = CONDUCTORS,
            options: KQCircuitsSolveOptions = KQCircuitsSolveOptions()) -> SolverRunCaseResult:
    root, case, checkpoint, pattern = evidence
    record = SolverRunCaseResult(case_id=case.case_id)
    KQCircuitsBackend().collect_result(case, checkpoint, root, SolverIdentity(name='kqcircuits', version='26.2-test'),
                                       options, conductor_ids, record)
    return record


# Collection without qualification must not attribute a matrix to other numerical controls
# than those of its preparation. The polynomial order is part of the deck, the mesh scale only
# of the receipt. Scheduling options are no numerical controls and may differ between runs.
@pytest.mark.parametrize('options, collected', [
    (KQCircuitsSolveOptions(), True),
    (KQCircuitsSolveOptions(threads_per_job=2, solver_timeout_seconds=7), True),
    (KQCircuitsSolveOptions(polynomial_order=3), False),
    (KQCircuitsSolveOptions(mesh_scale=.5), False),
])
def test_collection_requires_the_prepared_numerical_controls(evidence, options: KQCircuitsSolveOptions,
                                                            collected: bool):
    result = collect(evidence, options=options)
    if collected:
        assert result.status == SolverRunCaseResult.COLLECTED, result.diagnostics
    else:
        assert result.status == SolverRunCaseResult.INVALID_RESULT
        assert 'other numerical controls than requested' in result.diagnostics[0]
        assert not result.evaluations


def test_collect_unsymmetrized_reactions_offline(evidence):
    result = collect(evidence)
    assert result.status == SolverRunCaseResult.COLLECTED, result.diagnostics
    assert result.primary_derivation == Derivation.DISCRETE_REACTION
    assert len(result.evaluations) == 1
    assert 'cannot qualify' in result.diagnostics[0]
    # The consumer selects grounded conductors from the matrix of all conductors.
    evaluation, = result.evaluations
    assert not evaluation.HasField('measured_matrix')
    matrix = evaluation.native_matrix
    assert list(matrix.conductor_ids) == list(CONDUCTORS)
    for row, expected in zip(matrix.rows, ([3e-15, -2e-15, -1e-15], [-2e-15, 5e-15, -3e-15],
                                           [-1e-15, -3e-15, 4e-15]), strict=True):
        assert list(row.values) == pytest.approx(expected, rel=1e-14, abs=0)
    assert collect(evidence) == result


def test_preparation_records_the_conductors_in_the_order_of_collection(evidence):
    # KPEX checks the recorded conductors against the scene or the measurement before solving,
    # and requires a native matrix of exactly those. Terminals out of index order must not
    # change the order, which is that of the capacitance bodies.
    root, case, _, _ = evidence
    receipt = read_message(root / 'cases/example/inputs/Calibration_elmer/calibration-input.pb.json',
                           CalibrationInput())
    shuffled = CalibrationInput()
    shuffled.terminals.extend(reversed(receipt.terminals))
    recorded = prepared_conductor_ids(shuffled)
    evaluation, = collect(evidence, tuple(recorded)).evaluations
    assert list(evaluation.native_matrix.conductor_ids) == recorded == ['A', 'B', 'subs']


# A missing, unknown or repeated identity would mislabel or drop a matrix axis.
@pytest.mark.parametrize('conductor_ids', [('A', 'B'), (*CONDUCTORS, 'C'), ('A', 'B', 'B', 'subs')])
def test_collection_requires_exactly_the_requested_conductors(evidence, conductor_ids: Tuple[str, ...]):
    result = collect(evidence, conductor_ids)
    assert result.status == SolverRunCaseResult.INVALID_RESULT
    assert 'exactly the conductors of the case' in result.diagnostics[0]
    assert not result.evaluations


@pytest.mark.parametrize('defect', ['missing-mode', 'nonconverged', 'unfinished', 'version', 'mesh', 'missing-output', 'duplicate-terminal'])
def test_incomplete_execution_is_not_collected(evidence, defect: str):
    root, case, checkpoint, pattern = evidence
    log = root / case.log_path
    text = log.read_text(encoding='utf-8')
    if defect == 'missing-mode': text = text.replace('Mode 2 computed', 'Mode 2 missing')
    elif defect == 'nonconverged': text += 'LinearSolve: not converged\n'
    elif defect == 'unfinished': text = text.replace('ALL DONE', 'STOPPED')
    elif defect == 'version': text = text.replace('26.2-test', 'other')
    elif defect == 'mesh':
        (root / 'cases/example/inputs/Calibration_elmer/experiment/mesh.header').write_text('4 2 4\n1\n504 2\n', encoding='utf-8')
    elif defect == 'missing-output': del checkpoint.outputs[:]
    else:
        path = (root / case.primary_input_path).with_name('calibration-input.pb.json')
        data = read_message(path, CalibrationInput())
        data.terminals[0].index = 2
        write_message(path, data, replace=True)
    log.write_text(text, encoding='utf-8')
    result = collect(evidence)
    assert result.status == SolverRunCaseResult.INVALID_RESULT
    assert result.diagnostics and not result.evaluations


@pytest.mark.parametrize('before,after', [
    ('Tolerance = 1e-8', 'Tolerance = 1e-4'), ('$pn=2', '$pn=3'),
    ('Symmetric = False', 'Symmetric = True'), ('Coordinate Scaling = 1e-6', 'Coordinate Scaling = 1'),
    ('excitation_1_boundary', 'excitation_2_boundary'), ('Capacitance Body = 3', 'Potential = 0.0'),
    ('Max Iterations = Integer 500', 'Max Iterations = Integer 10'),
    ('../../postpro/capacitance.dat', 'stale.dat'), ('Mesh DB "." "experiment"', 'Mesh DB "." "other"'),
])
def test_native_input_must_match_saved_experiment(evidence, before: str, after: str):
    root, case, _, _ = evidence
    path = root / case.primary_input_path
    text = path.read_text(encoding='utf-8')
    assert before in text
    path.write_text(text.replace(before, after), encoding='utf-8')
    assert collect(evidence).status == SolverRunCaseResult.INVALID_RESULT


@pytest.mark.parametrize('name,value', [
    ('mesh_scale', 0), ('mesh_scale', -1), ('mesh_scale', float('nan')), ('mesh_scale', float('inf')),
    ('mesh_scale', 10**400), ('mesh_scale', True), ('mesh_scale', 1e308), ('mesh_scale', 1e-324),
    ('linear_solver_tolerance', 0), ('linear_solver_tolerance', 1), ('linear_solver_tolerance', 1.01),
    ('polynomial_order', 0), ('polynomial_order', 4), ('polynomial_order', 2.0), ('polynomial_order', True),
    ('linear_solver_max_iterations', 0), ('linear_solver_max_iterations', 2**31),
    ('mesh_size_max_um', 0.5), ('outer_boundary', 0), ('outer_boundary', 30.0),
])
def test_controls_reject_invalid_values_before_meshing(name: str, value):
    with pytest.raises(FieldSolverError):
        replace(KQCircuitsSolveOptions(), **{name: value})


@pytest.mark.parametrize('order', [1, 2, 3])
def test_controls_roundtrip_at_supported_orders(order: int):
    options = KQCircuitsSolveOptions(polynomial_order=order, mesh_scale=0.5, linear_solver_max_iterations=2**31-1)
    assert options_from_message(options_message(options)) == options
    with pytest.raises(FieldSolverError):
        controls_message(Any())


def test_cold_backend_and_saved_controls_need_no_native_libraries(tmp_path: Path):
    path = write_message(tmp_path / 'manifest.pb.json', CalibrationRunManifest(options=options_message(KQCircuitsSolveOptions())))
    code = """
import sys
from pathlib import Path
from kpex.plugin_api.v1.artifacts import read_message
from kpex.calibration.backend import calibration_backend
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationRunManifest
from klayout_pex_plugins.kqcircuits.protobuf.calibration_pb2 import CalibrationControls
value = read_message(Path(sys.argv[1]), CalibrationRunManifest())
assert value.options.solver_controls.Is(CalibrationControls.DESCRIPTOR)
assert calibration_backend('kqcircuits').default_executable() == 'ElmerSolver'
assert not any(name.startswith(('klayout.', 'gmsh', 'kqcircuits.')) for name in sys.modules)
"""
    result = subprocess.run([sys.executable, '-c', code, str(path)], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


def test_refinement_pins_mesh_and_changes_exactly_one_control(evidence):
    root, case, checkpoint, pattern = evidence
    manifest = CalibrationRunManifest(options=options_message(KQCircuitsSolveOptions()), cases=[case])
    run = SimpleNamespace(manifest=manifest, root=root, collection=SimpleNamespace(run_manifest=SimpleNamespace(path='manifest.json')),
                           preparation=SimpleNamespace(domain_margin_grid=20))
    measurement = SimpleNamespace(run=run, pattern=pattern, scene=PEX25DScene(),
                                  solver_inputs=tuple((item.path, item.sha256) for item in case.inputs))
    backend = KQCircuitsBackend()
    assert backend.refinement_controls(measurement, Axis.INITIAL_MESH_SIZE).parameter_value == 1
    invariants = backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE)
    assert len(invariants) == 8
    path = (root / case.primary_input_path).with_name('calibration-input.pb.json')
    receipt = read_message(path, CalibrationInput())
    receipt.controls.linear_solver_tolerance = 1e-6
    write_message(path, receipt, replace=True)
    primary = root / case.primary_input_path
    primary.write_text(primary.read_text(encoding='utf-8').replace('Tolerance = 1e-8', 'Tolerance = 1e-6'), encoding='utf-8')
    assert backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE) == invariants
    with pytest.raises(CalibrationError, match='immutable preparation receipt'):
        backend.refinement_controls(measurement, Axis.INITIAL_MESH_SIZE)
    receipt.controls.mesh_scale = 0.5
    write_message(path, receipt, replace=True)
    assert backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE) != invariants
    measurement.solver_inputs = measurement.solver_inputs[:-1]
    with pytest.raises(CalibrationError, match='complete declared Elmer mesh'):
        backend.refinement_inputs(measurement, Axis.LINEAR_SOLVER_TOLERANCE)


def test_mesh_refinement_needs_increasing_actual_tetrahedron_counts():
    levels = [CalibrationRefinementLevel(parameter_value=size) for size in (2, 1, 0.5)]
    for level, count in zip(levels, (10, 20, 40)):
        level.solver_statistics.Pack(CalibrationStatistics(mesh_tetrahedra=count))
    backend = KQCircuitsBackend()
    assert not backend.refinement_diagnostics(Axis.INITIAL_MESH_SIZE, levels)
    levels[-1].solver_statistics.Pack(CalibrationStatistics(mesh_tetrahedra=20))
    assert 'strictly increase' in ' '.join(backend.refinement_diagnostics(Axis.INITIAL_MESH_SIZE, levels))
    with pytest.raises(NotImplementedError):
        backend.refinement_diagnostics(Axis.ADAPTIVE_MESH_REFINEMENT, levels)


def test_directed_matrix_and_nonzero_exterior_residue_are_preserved(tmp_path: Path):
    path = tmp_path / 'capacitance.dat'
    path.write_text('1e-20 2e-15 1e-15\n2.2e-15 0 3e-15\n1.1e-15 3e-15 -1e-20\n', encoding='utf-8')
    # The requested identities are a set; the native order is the terminal order.
    native = read_matrix(path, {1:'A', 2:'B', 3:'subs'}, ['subs', 'B', 'A'])
    assert list(native.conductor_ids) == ['A', 'B', 'subs']
    assert native.rows[0].values[1] == -2e-15
    assert native.rows[1].values[0] == -2.2e-15
    assert native.rows[0].values[0] == pytest.approx(3e-15+1e-20, rel=1e-14, abs=0)


@pytest.mark.parametrize('contents', ['', '0 1\n1 0\n', '0 1 2\n1 0\n2 1 0',
    'nan 1 2\n1 0 3\n2 3 0', '1e308 1e308 0\n0 0 0\n0 0 0'])
def test_malformed_or_overflowed_native_matrix_is_rejected(tmp_path: Path, contents: str):
    path = tmp_path / 'capacitance.dat'
    path.write_text(contents, encoding='utf-8')
    with pytest.raises(FieldSolverError):
        read_matrix(path, {1:'A', 2:'B', 3:'subs'}, ['A', 'B', 'subs'])
