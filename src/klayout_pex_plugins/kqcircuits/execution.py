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

"""Prepare immutable native Elmer inputs through the released KQCircuits exporter."""

import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Tuple

from packaging.version import Version, InvalidVersion

from kpex.common.solver_runner import run_solver, SolverExecutionError
from kpex.plugin_api.v1.field_solver import FieldSolverError
from kpex.plugin_api.v1.artifacts import sha256_file, write_message
from kpex_protobuf.kpex.result.solver_run_pb2 import SolverRunCase
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity, SolverArtifactRole as Role
from .options import KQCircuitsSolveOptions, controls_message, options_message
from .protobuf.calibration_pb2 import CalibrationInput, CalibrationStatistics

NATIVE_LOG_LEVEL = 10
"""Elmer emits per-excitation completion evidence at this verbosity."""


def solver_identity(executable: str) -> SolverIdentity:
    located = shutil.which(executable)
    if located is None:
        raise FieldSolverError(f"Elmer executable '{executable}' was not found")
    path = Path(located).resolve()
    digest = sha256_file(path)
    try:
        result = subprocess.run([str(path), '--version'], capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FieldSolverError(f"Cannot identify Elmer executable '{path}': {exc}") from exc
    versions = re.findall(r'^MAIN:\s+Version:\s*(\S+)', result.stdout + result.stderr, re.MULTILINE)
    if result.returncode or len(versions) != 1 or sha256_file(path) != digest:
        raise FieldSolverError(f'Elmer version detection failed or its executable changed: {result.stderr}')
    return SolverIdentity(name='kqcircuits', version=versions[0], executable_path=str(path),
                          executable_sha256=digest, operating_system=platform.system(),
                          architecture=platform.machine(), operating_system_release=platform.release())


def mesh_statistics(directory: Path) -> CalibrationStatistics:
    try:
        lines = (directory / 'mesh.header').read_text(encoding='utf-8').splitlines()
        nodes, elements, boundaries = [int(value) for value in lines[0].split()]
        count = int(lines[1])
        kinds = [tuple(int(value) for value in line.split()) for line in lines[2:2 + count]]
        tetrahedra = sum(number for kind, number in kinds if kind == 504)
        if min(nodes, elements, tetrahedra) <= 0 or boundaries < 0 or len(kinds) != count:
            raise ValueError('invalid native mesh counts')
    except (OSError, UnicodeError, ValueError, IndexError) as exc:
        raise FieldSolverError(f"Cannot read Elmer mesh statistics '{directory}': {exc}") from exc
    return CalibrationStatistics(mesh_nodes=nodes, mesh_tetrahedra=tetrahedra)


def _python_probe(executable: str, expression: str) -> str:
    try:
        result = subprocess.run([executable, '-c', expression], capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise FieldSolverError(f'Cannot inspect KQCircuits Python environment: {exc}') from exc
    value = result.stdout.strip()
    if result.returncode or not value or len(value.splitlines()) != 1:
        raise FieldSolverError(f'Cannot inspect KQCircuits Python environment: {result.stderr or value}')
    return value


def _prepare_command(arguments: Tuple[str, ...], log: Path, cwd: Path, options: KQCircuitsSolveOptions,
                     environment: Dict[str, str]):
    try:
        run_solver(arguments, str(log), name='KQCircuits preparation', cwd=str(cwd),
                   timeout_seconds=options.solver_timeout_seconds, env=environment)
    except SolverExecutionError as exc:
        raise FieldSolverError(f'KQCircuits preparation failed; see {log}: {exc}') from exc


def prepared_conductor_ids(metadata: CalibrationInput) -> List[str]:
    """The conductors of the native matrix, in the order of its capacitance bodies."""
    return [terminal.conductor_id for terminal in sorted(metadata.terminals, key=lambda terminal: terminal.index)]


def check_deck(primary: Path, metadata: CalibrationInput):
    """Check semantics as well as hashes before accepting saved native evidence."""
    options = options_from_input(metadata)
    text = primary.read_text(encoding='utf-8')
    expected = {
        'Max Output Level': NATIVE_LOG_LEVEL,
        'Coordinate Scaling': 1e-6,
        'Linear System Convergence Tolerance': options.linear_solver_tolerance,
        'Linear System Max Iterations': options.linear_solver_max_iterations,
        '$pn': options.polynomial_order,
    }
    for key, value in expected.items():
        matches = re.findall(r'^\s*' + re.escape(key) + r'\s*=\s*(?:Real\s+|Integer\s+)?([^!\n]+)',
                             text, re.MULTILINE | re.IGNORECASE)
        try:
            equal = len(matches) == 1 and float(matches[0].strip()) == value
        except ValueError:
            equal = False
        if not equal:
            raise FieldSolverError(f'Elmer input differs from recorded {key}')
    for setting in ('Constraint Modes Matrix Symmetric = False',
                    'Calculate Capacitance Matrix = True',
                    'Linear System Abort Not Converged = Logical True',
                    'Procedure = "StatElecSolveVec" "StatElecSolver"'):
        if text.count(setting) != 1:
            raise FieldSolverError(f'Elmer input must declare {setting}')
    blocks = re.findall(r'^Boundary Condition \d+\s*\n(.*?)^End\s*$', text, re.MULTILINE | re.DOTALL)
    actual = []
    for block in blocks:
        names = re.findall(r'Target Boundaries\(1\) = \$ (\w+)', block)
        indices = re.findall(r'Capacitance Body = (?:Integer )?(\d+)', block)
        if indices:
            if len(names) != 1 or len(indices) != 1:
                raise FieldSolverError('Elmer terminal boundary mapping is ambiguous')
            actual.append((int(indices[0]), names[0]))
    expected_terminals = [(terminal.index, terminal.boundary_name) for terminal in metadata.terminals]
    if (len(set(expected_terminals)) != len(expected_terminals)
            or sorted(actual) != sorted(expected_terminals)):
        raise FieldSolverError('Elmer input terminal boundaries differ from the saved mapping')
    if re.search(r'^\s*Potential\s*=|Electric Infinity', text, re.MULTILINE | re.IGNORECASE):
        raise FieldSolverError('Elmer calibration requires explicit excitation of every conductor and zero exterior flux')
    if (text.count(f'INCLUDE {metadata.mesh_directory}/mesh.names') != 1
            or text.count(f'Mesh DB "." "{metadata.mesh_directory}"') != 1
            or text.count('Capacitance Matrix Filename = ../../postpro/capacitance.dat') != 1):
        raise FieldSolverError('Elmer input mesh or output path differs from the declared artifacts')


def options_from_input(metadata: CalibrationInput) -> KQCircuitsSolveOptions:
    from kpex_protobuf.kpex.result.solver_run_pb2 import SolverRunOptions
    from .options import options_from_message
    message = SolverRunOptions(jobs=1, threads_per_job=1, solver_timeout_seconds=1)
    message.solver_controls.Pack(metadata.controls)
    return options_from_message(message)


def prepare_case(scene: PEX25DScene, directory: Path, options: KQCircuitsSolveOptions,
                 case: SolverRunCase) -> Tuple[List[Path], Path]:
    from .exporter import KQCircuitsSceneExporter, simulation_name
    from .model import build_model, side_contacts
    python = shutil.which(os.environ.get('KQCIRCUITS_PYTHON', sys.executable))
    grid = shutil.which('ElmerGrid')
    if python is None or grid is None:
        raise FieldSolverError('KQCircuits preparation needs its Python environment and ElmerGrid on PATH')
    kqc_version = _python_probe(python, 'from importlib.metadata import version; print(version("kqcircuits"))')
    try:
        if Version(kqc_version) < Version('4.9.20'):
            raise FieldSolverError('KQCircuits 4.9.20 or later is required')
    except InvalidVersion as exc:
        raise FieldSolverError(f'Invalid KQCircuits version: {kqc_version}') from exc
    gmsh_version = _python_probe(python, 'import gmsh; print(gmsh.__version__)')
    grid_hash = sha256_file(Path(grid))
    model = build_model(scene, 8)
    ground = [item for item in model.excitations if item.number == 0]
    if len(ground) != 1:
        raise FieldSolverError('KQCircuits calibration needs one explicit finite reference conductor')
    size = options.mesh_size_sidewall_um * options.mesh_scale
    mesh = {f'{conductor}&{dielectric}': [size, size, 0.5]
            for conductor, dielectric in side_contacts(model)}
    mesh['global_max'] = options.mesh_size_max_um * options.mesh_scale
    settings = {'mesh_size': mesh, 'p_element_order': options.polynomial_order,
                'maximum_passes': 1, 'minimum_passes': 1, 'vtu_output': False,
                'convergence_tolerance': options.linear_solver_tolerance,
                'max_iterations': options.linear_solver_max_iterations,
                'abort_not_converged': True, 'electric_infinity_bc': False}
    paths = [Path(path) for path in KQCircuitsSceneExporter().export(
        scene, output_dir_path=str(directory), prefix='Calibration_',
        options={'solution': settings, 'workflow': {'n_workers': 1, 'elmer_n_processes': 1,
                 'elmer_n_threads': options.threads_per_job, 'gmsh_n_threads': options.threads_per_job,
                 'python_executable': python}})]
    environment = os.environ.copy()
    for key in ('OMP_NUM_THREADS', 'OMP_THREAD_LIMIT', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        environment[key] = str(options.threads_per_job)
    _prepare_command((python, str(paths[0]), '-q'), directory / 'export.log', directory, options, environment)
    native = directory / 'Calibration_elmer'
    name = simulation_name(scene)
    _prepare_command((python, 'scripts/run.py', f'{name}.json', '--skip-elmer', '--skip-paraview', '-q'),
                     directory / 'mesh.log', native, options, environment)
    if sha256_file(Path(grid)) != grid_hash:
        raise FieldSolverError('ElmerGrid changed during preparation')
    original = (native / name / f'{name}.sif').read_text(encoding='utf-8')
    if original.count('  Potential = 0.0') != 1 or original.count('  Calculate Capacitance Matrix = True') != 1:
        raise FieldSolverError('Unsupported KQCircuits Elmer deck: expected one ground and one capacitance solver')
    last_index = max(item.number for item in model.excitations) + 1
    text = original.replace('  Potential = 0.0', f'  Capacitance Body = {last_index}')
    text = text.replace('  Calculate Capacitance Matrix = True',
                        '  Calculate Capacitance Matrix = True\n  Constraint Modes Matrix Symmetric = False')
    text = text.replace(f'{name}/capacitance.dat', '../../postpro/capacitance.dat')
    text, log_settings = re.subn(r'Max Output Level = \d+', f'Max Output Level = {NATIVE_LOG_LEVEL}', text)
    if log_settings != 1:
        raise FieldSolverError('Elmer input must declare exactly one log verbosity')
    primary = native / 'run.sif'
    primary.write_text(text, encoding='utf-8')
    metadata = CalibrationInput(controls=controls_message(options_message(options).solver_controls),
                                mesh_statistics=mesh_statistics(native / name),
                                kqcircuits_version=kqc_version, gmsh_version=gmsh_version,
                                elmer_grid_sha256=grid_hash, python_executable=python, mesh_directory=name)
    for item in model.excitations:
        metadata.terminals.add(index=last_index if item.number == 0 else item.number,
                               conductor_id=item.solver_name, boundary_name=f'excitation_{item.number}_boundary')
    metadata.terminals.sort(key=lambda terminal: terminal.index)
    check_deck(primary, metadata)
    case.conductor_ids.extend(prepared_conductor_ids(metadata))
    receipt = write_message(native / 'calibration-input.pb.json', metadata)
    (directory.parent / 'postpro').mkdir()
    case.outputs.add(path=f'cases/{case.case_id}/postpro/capacitance.dat', role=Role.NUMERICAL_REPORT, required=True)
    mesh_paths = [native / name / filename for filename in
                  ('mesh.header', 'mesh.nodes', 'mesh.elements', 'mesh.boundary', 'mesh.names', 'entities.sif')]
    return [*paths, primary, receipt, native / f'{name}.json', *mesh_paths,
            directory / 'export.log', directory / 'mesh.log'], primary
