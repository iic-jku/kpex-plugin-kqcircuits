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

"""Read unsymmetrized Elmer lumped coefficients without altering directed evidence."""

from pathlib import Path
from typing import Collection, Dict

import numpy as np

from kpex.plugin_api.v1.field_solver import FieldSolverError
from kpex_protobuf.kpex.result.capacitance_matrix_pb2 import (
    MaxwellCapacitanceMatrix as Matrix, ElectrostaticBoundaryConditions as Boundary,
)


def read_matrix(path: Path, terminals: Dict[int, str], conductor_ids: Collection[str]) -> Matrix:
    """Return the native matrix of all conductors, one excitation per row in terminal order.

    The terminals must identify exactly conductor_ids, all conductors of the case.
    """
    count = len(terminals)
    names = [terminals[index] for index in sorted(terminals)]
    if (count < 2 or sorted(terminals) != list(range(1, count + 1))
            or any(not name for name in names) or len(set(names)) != count
            or len(set(conductor_ids)) != len(conductor_ids) or set(names) != set(conductor_ids)):
        raise FieldSolverError('KQCircuits requires distinct, contiguous terminal indices '
                               'of exactly the conductors of the case')
    try:
        rows = [[float(token.replace('D', 'E').replace('d', 'e')) for token in line.split()]
                for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
        if len(rows) != count or any(len(row) != count for row in rows):
            raise ValueError(f'expected a {count} by {count} matrix')
        lumped = np.asarray(rows, dtype=float)
        if not np.isfinite(lumped).all():
            raise ValueError('non-finite capacitance')
        # Elmer stores one excitation per row. Off-diagonal lumped entries
        # are positive pair capacitances; the diagonal is coupling to the
        # exterior reference. Preserve every direction and signed residue.
        # Elmer SolverUtils.F90: StoreLumpedFluxes / FinalizeLumpedMatrix:
        # https://github.com/ElmerCSC/elmerfem/blob/release-26.2/fem/src/SolverUtils.F90
        with np.errstate(over='raise', invalid='raise'):
            values = -lumped
            np.fill_diagonal(values, np.sum(lumped, axis=1))
    except (OSError, UnicodeError, ValueError, ArithmeticError) as exc:
        raise FieldSolverError(f"Cannot read KQCircuits/Elmer capacitance matrix '{path}': {exc}") from exc
    native = Matrix(unit=Matrix.FARAD, conductor_ids=names,
                    native_labels=[f'excitation_{index}' for index in sorted(terminals)],
                    conductor_selection=Matrix.ALL_CONDUCTORS,
                    index_convention=Matrix.EXCITATION_ROWS, source_value_scale_to_farads=1)
    native.boundary_conditions.outer_boundary = Boundary.ZERO_NORMAL_FLUX
    for row in values:
        native.rows.add(values=row)
    return native
