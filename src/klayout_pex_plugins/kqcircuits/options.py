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

"""Typed controls for reproducible, non-adaptive KQCircuits/Elmer calibration."""

from dataclasses import dataclass
import math

from google.protobuf.any_pb2 import Any
from google.protobuf.message import DecodeError

from kpex.plugin_api.v1.calibration import CalibrationError, SolveOptions
from kpex_protobuf.kpex.calibration.solving_pb2 import CalibrationSolveOptions
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import ElectrostaticBoundaryConditions as Boundary
from .protobuf.calibration_pb2 import CalibrationControls


@dataclass(frozen=True)
class KQCircuitsSolveOptions(SolveOptions):
    mesh_size_sidewall_um: float = 1.0
    mesh_size_max_um: float = 4.0
    mesh_scale: float = 1.0
    polynomial_order: int = 2
    outer_boundary: int = Boundary.ZERO_NORMAL_FLUX
    linear_solver_tolerance: float = 1e-8
    linear_solver_max_iterations: int = 500

    def __post_init__(self):
        super().__post_init__()
        for name in ('mesh_size_sidewall_um', 'mesh_size_max_um', 'mesh_scale', 'linear_solver_tolerance'):
            value = getattr(self, name)
            try:
                valid = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
            except OverflowError:
                valid = False
            if not valid:
                raise CalibrationError(f'{name} must be finite and positive')
        if self.linear_solver_tolerance >= 1:
            raise CalibrationError('linear_solver_tolerance must be less than 1')
        if self.mesh_size_max_um < self.mesh_size_sidewall_um:
            raise CalibrationError('mesh_size_max_um must be at least mesh_size_sidewall_um')
        for value in (self.mesh_size_sidewall_um, self.mesh_size_max_um):
            if not math.isfinite(value * self.mesh_scale) or value * self.mesh_scale <= 0:
                raise CalibrationError('Scaled mesh lengths must be finite and positive')
        if (isinstance(self.polynomial_order, bool) or not isinstance(self.polynomial_order, int)
                or self.polynomial_order not in (1, 2, 3)):
            raise CalibrationError('polynomial_order must be 1, 2 or 3')
        if (isinstance(self.linear_solver_max_iterations, bool)
                or not isinstance(self.linear_solver_max_iterations, int)
                or not 1 <= self.linear_solver_max_iterations <= 2**31 - 1):
            raise CalibrationError('linear_solver_max_iterations must be a positive signed 32-bit integer')
        if (isinstance(self.outer_boundary, bool) or not isinstance(self.outer_boundary, int)
                or self.outer_boundary != Boundary.ZERO_NORMAL_FLUX):
            raise CalibrationError('outer_boundary must be ZERO_NORMAL_FLUX')


def controls_message(payload: Any) -> CalibrationControls:
    controls = CalibrationControls()
    try:
        if not payload.Unpack(controls):
            raise CalibrationError(f'KQCircuits requires {CalibrationControls.DESCRIPTOR.full_name}')
    except DecodeError as exc:
        raise CalibrationError('Invalid KQCircuits controls payload') from exc
    return controls


def options_message(options: KQCircuitsSolveOptions) -> CalibrationSolveOptions:
    if not isinstance(options, KQCircuitsSolveOptions):
        raise CalibrationError('KQCircuits requires KQCircuitsSolveOptions')
    result = CalibrationSolveOptions(jobs=options.jobs, threads_per_job=options.threads_per_job,
                                    solver_timeout_seconds=options.solver_timeout_seconds)
    result.solver_controls.Pack(CalibrationControls(**{
        field.name: getattr(options, field.name) for field in CalibrationControls.DESCRIPTOR.fields}))
    return result


def options_from_message(message: CalibrationSolveOptions) -> KQCircuitsSolveOptions:
    controls = controls_message(message.solver_controls)
    return KQCircuitsSolveOptions(jobs=message.jobs, threads_per_job=message.threads_per_job,
                                 solver_timeout_seconds=message.solver_timeout_seconds,
                                 **{field.name: getattr(controls, field.name)
                                    for field in CalibrationControls.DESCRIPTOR.fields})
