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

"""KQCircuits calibration execution, offline collection and refinement evidence."""

import hashlib
import math
from pathlib import Path
import re
from typing import List, Sequence, Tuple, TYPE_CHECKING

from google.protobuf.any_pb2 import Any
from google.protobuf.message import DecodeError

from kpex.plugin_api.v1.calibration import CalibrationError, RefinementControls, SolveOptions
from kpex.plugin_api.v1.calibration_artifacts import artifact_path, read_message, artifact_reference
from kpex_protobuf.kpex.calibration.solving_pb2 import (
    CalibrationCaseResult, CalibrationRunCase, CalibrationRunCheckpoint, CalibrationRunManifest, CalibrationSolveOptions,
)
from kpex_protobuf.kpex.calibration.preparation_pb2 import CalibrationCase
from kpex_protobuf.kpex.calibration.qualification_pb2 import CalibrationRefinementAxis as Axis, CalibrationRefinementLevel
from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import CapacitanceDerivation as Derivation
from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverIdentity
from .options import KQCircuitsSolveOptions, controls_message, options_message, options_from_message
from .protobuf.calibration_pb2 import CalibrationInput, CalibrationStatistics
from .results import read_matrix
from .execution import check_deck, mesh_statistics

if TYPE_CHECKING:
    from kpex.calibration.qualification_evidence import QualificationMeasurement


def _statistics(payload: Any) -> CalibrationStatistics:
    result = CalibrationStatistics()
    try:
        if not payload.Unpack(result):
            raise CalibrationError('KQCircuits requires typed CalibrationStatistics')
    except DecodeError as exc:
        raise CalibrationError('Invalid KQCircuits statistics payload') from exc
    return result


def _collect(case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint, pattern: CalibrationCase,
             root: Path, version: str) -> CalibrationCaseResult:
    primary = artifact_path(root, case.primary_input_path)
    metadata_path = primary.with_name('calibration-input.pb.json')
    if metadata_path.relative_to(root).as_posix() not in {item.path for item in case.inputs}:
        raise CalibrationError('KQCircuits terminal mapping is absent from the saved inputs')
    metadata = read_message(metadata_path, CalibrationInput())
    check_deck(primary, metadata)
    terminals = {terminal.index: terminal.conductor_id for terminal in metadata.terminals}
    if len(terminals) != len(metadata.terminals):
        raise CalibrationError('KQCircuits input repeats a terminal index')
    mesh = artifact_path(primary.parent, f'{metadata.mesh_directory}/mesh.header').parent
    if mesh_statistics(mesh) != metadata.mesh_statistics:
        raise CalibrationError('Elmer mesh counts differ from the preparation receipt')
    relative = f'cases/{case.case_id}/postpro/capacitance.dat'
    if relative not in {item.artifact.path for item in checkpoint.outputs}:
        raise CalibrationError(f"Missing declared Elmer output '{relative}'")
    matrix = artifact_path(root, relative)
    log = artifact_path(root, case.log_path)
    text = log.read_text(encoding='utf-8', errors='replace')
    versions = re.findall(r'^MAIN:\s+Version:\s*(\S+)', text, re.MULTILINE)
    modes = [int(value) for value in re.findall(
        r'^ConstraintModesDriver: Mode (\d+) computed, doing some postprocessing', text, re.MULTILINE)]
    if versions != [version]:
        raise CalibrationError('Elmer native log version differs from the recorded executable')
    if (modes != list(range(1, len(terminals) + 1))
            or 'MAIN: *** Elmer Solver: ALL DONE ***' not in text
            or re.search(r'did not converge|not converged|exceeded.*iterations|^FATAL', text, re.I | re.M)):
        raise CalibrationError('Elmer did not finish converged solves for every declared terminal')
    native, measured = read_matrix(matrix, terminals, list(pattern.measurement.conductor_order),
                                   pattern.measurement.reference.profile)
    record = CalibrationCaseResult(status=CalibrationCaseResult.COLLECTED,
                                   primary_derivation=Derivation.DISCRETE_REACTION)
    evaluation = record.evaluations.add(derivation=Derivation.DISCRETE_REACTION,
                                        native_matrix=native, measured_matrix=measured)
    evaluation.source_artifacts.extend(artifact_reference(path, root) for path in (matrix, log))
    record.solver_statistics.Pack(metadata.mesh_statistics)
    record.diagnostics.append('Independent surface-charge integration is unavailable; discrete reactions alone cannot qualify a fit')
    return record


class KQCircuitsCalibrationBackend:
    @classmethod
    def solver_name(cls) -> str:
        return 'kqcircuits'

    def default_executable(self) -> str:
        return 'ElmerSolver'

    def default_options(self) -> KQCircuitsSolveOptions:
        return KQCircuitsSolveOptions()

    def options_message(self, options: SolveOptions) -> CalibrationSolveOptions:
        return options_message(options)

    def options_from_message(self, options: CalibrationSolveOptions) -> KQCircuitsSolveOptions:
        return options_from_message(options)

    def solver_identity(self, executable: str) -> SolverIdentity:
        from .execution import solver_identity
        return solver_identity(executable)

    def prepare_case(self, scene: PEX25DScene, directory: Path, options: KQCircuitsSolveOptions,
                     solver: SolverIdentity, case: CalibrationRunCase) -> Tuple[List[Path], Path]:
        from .execution import prepare_case
        return prepare_case(scene, directory, options, case)

    def execution_arguments(self, case: CalibrationRunCase, solver: SolverIdentity, root: Path,
                            options: KQCircuitsSolveOptions) -> Tuple[str, ...]:
        primary = artifact_path(root, case.primary_input_path)
        # solver_identity resolves the native binary, avoiding launcher/MPI ambiguity.
        return (solver.executable_path, str(primary))

    @classmethod
    def required_refinement_axes(cls) -> Tuple[int, ...]:
        return (Axis.LINEAR_SOLVER_TOLERANCE, Axis.INITIAL_MESH_SIZE, Axis.DOMAIN_MARGIN)

    @classmethod
    def supported_refinement_axes(cls) -> Tuple[int, ...]:
        return cls.required_refinement_axes()

    def validate_run(self, manifest: CalibrationRunManifest, *, qualification: bool):
        if manifest.solver.name.rsplit(':', 1)[-1] != self.solver_name():
            raise CalibrationError('KQCircuits backend received a different solver identity')
        options_from_message(manifest.options)
        if qualification and not manifest.solver.version:
            raise CalibrationError('KQCircuits qualification requires its recorded version')

    def collect_result(self, case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint,
                       pattern: CalibrationCase, root: Path, version: str, record: CalibrationCaseResult):
        try:
            result = _collect(case, checkpoint, pattern, root, version)
        except (CalibrationError, OSError, UnicodeError) as exc:
            record.status = CalibrationCaseResult.INVALID_RESULT
            record.diagnostics.append(str(exc))
            return
        record.status = result.status
        record.primary_derivation = result.primary_derivation
        record.evaluations.extend(result.evaluations)
        record.diagnostics.extend(result.diagnostics)
        record.solver_statistics.CopyFrom(result.solver_statistics)

    def verify_result(self, case: CalibrationRunCase, checkpoint: CalibrationRunCheckpoint,
                      pattern: CalibrationCase, root: Path, record: CalibrationCaseResult, version: str):
        try:
            actual = _collect(case, checkpoint, pattern, root, version)
        except (OSError, UnicodeError) as exc:
            raise CalibrationError(f"Cannot verify KQCircuits case '{record.case_id}': {exc}") from exc
        if (record.status != actual.status or record.primary_derivation != actual.primary_derivation
                or record.evaluations != actual.evaluations or record.solver_statistics != actual.solver_statistics
                or record.diagnostics != actual.diagnostics):
            raise CalibrationError(f"Collected KQCircuits result '{record.case_id}' differs from its native evidence")

    def refinement_controls(self, measurement: 'QualificationMeasurement', axis: int) -> RefinementControls:
        fixed = CalibrationSolveOptions()
        fixed.CopyFrom(measurement.run.manifest.options)
        fixed.ClearField('jobs')
        fixed.ClearField('solver_timeout_seconds')
        controls = controls_message(fixed.solver_controls)
        run = measurement.run
        case = next(item for item in run.manifest.cases if item.case_id == measurement.pattern.id)
        root = (run.root / run.collection.run_manifest.path).parent
        primary = artifact_path(root, case.primary_input_path)
        metadata = read_message(primary.with_name('calibration-input.pb.json'), CalibrationInput())
        if metadata.controls != controls:
            raise CalibrationError('KQCircuits run controls differ from its immutable preparation receipt')
        check_deck(primary, metadata)
        scene = PEX25DScene()
        scene.CopyFrom(measurement.scene)
        match axis:
            case Axis.LINEAR_SOLVER_TOLERANCE:
                value = controls.linear_solver_tolerance
                controls.ClearField('linear_solver_tolerance')
            case Axis.INITIAL_MESH_SIZE:
                value = controls.mesh_size_sidewall_um * controls.mesh_scale
                controls.ClearField('mesh_scale')
            case Axis.DOMAIN_MARGIN:
                value = measurement.run.preparation.domain_margin_grid
                scene.domain.ClearField('box')
                scene.domain.ClearField('applied_margin')
            case _:
                raise NotImplementedError(f'KQCircuits calibration refinement axis {axis}')
        fixed.solver_controls.Pack(controls)
        return RefinementControls(value, fixed, scene, True)

    @classmethod
    def refinement_statistics(cls, record: CalibrationCaseResult) -> Any:
        payload = Any()
        payload.Pack(_statistics(record.solver_statistics))
        return payload

    @classmethod
    def refinement_inputs(cls, measurement: 'QualificationMeasurement', axis: int) -> Tuple[Tuple[str, str], ...]:
        if axis not in cls.supported_refinement_axes():
            raise NotImplementedError(f'KQCircuits refinement inputs for axis {axis}')
        if axis == Axis.LINEAR_SOLVER_TOLERANCE:
            # The deck and typed receipt change tolerance. Other controls and
            # conductor identities are checked semantically; the mesh stays exact.
            run = measurement.run
            case = next(item for item in run.manifest.cases if item.case_id == measurement.pattern.id)
            root = (run.root / run.collection.run_manifest.path).parent
            primary = artifact_path(root, case.primary_input_path)
            path = primary.with_name('calibration-input.pb.json')
            receipt = read_message(path, CalibrationInput())
            mesh_prefix = (primary.parent / receipt.mesh_directory).relative_to(root).as_posix() + '/'
            retained = tuple(item for item in measurement.solver_inputs if item[0].startswith(mesh_prefix))
            expected = {'mesh.header', 'mesh.nodes', 'mesh.elements', 'mesh.boundary', 'mesh.names', 'entities.sif'}
            if {Path(name).name for name, _ in retained} != expected:
                raise CalibrationError('KQCircuits linear refinement requires the complete declared Elmer mesh')
            receipt.controls.ClearField('linear_solver_tolerance')
            digest = hashlib.sha256(receipt.SerializeToString(deterministic=True)).hexdigest()
            text = primary.read_text(encoding='utf-8')
            text, count = re.subn(r'^\s*Linear System Convergence Tolerance\s*=.*$', '', text, flags=re.MULTILINE)
            if count != 1:
                raise CalibrationError('Elmer input must declare exactly one linear tolerance')
            native_digest = hashlib.sha256(text.encode('utf-8')).hexdigest()
            return (*retained, (path.relative_to(root).as_posix(), digest),
                    (case.primary_input_path, native_digest))
        return ()

    @classmethod
    def refinement_diagnostics(cls, axis: int, levels: Sequence[CalibrationRefinementLevel]) -> List[str]:
        if axis not in cls.supported_refinement_axes():
            raise NotImplementedError(f'KQCircuits refinement diagnostics for axis {axis}')
        messages = []
        values = [level.parameter_value for level in levels]
        increasing = axis == Axis.DOMAIN_MARGIN
        if any(not math.isfinite(value) or value <= 0 for value in values) or any(
                not (left < right if increasing else left > right) for left, right in zip(values, values[1:])):
            messages.append('Refinement controls must be positive and strictly ordered from coarse to fine')
        if axis == Axis.INITIAL_MESH_SIZE:
            counts = [_statistics(level.solver_statistics).mesh_tetrahedra for level in levels]
            if not all(counts) or any(left >= right for left, right in zip(counts, counts[1:])):
                messages.append('Observed tetrahedron counts must be present and strictly increase')
        return messages


def create_calibration_backend() -> KQCircuitsCalibrationBackend:
    return KQCircuitsCalibrationBackend()
