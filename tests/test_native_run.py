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

"""The backend with the real KQCircuits, Gmsh and Elmer, compared with an exact field solution.

The scene has three walls across the whole domain, whose outer boundary has zero normal flux:

    GND | 1 um | neta | 2 um | netb      oxide below 0.5 um, air up to 2 um, 2 um deep

The potential is linear between two walls, in both dielectrics, as their interface is parallel
to the field. So each pair of neighbours is a plate capacitor without fringing, and neta
shields netb from GND completely.
"""

from pathlib import Path
import threading
from typing import Final

import numpy as np
import pytest
from scipy.constants import epsilon_0

SCENE_PATH: Final[Path] = Path(__file__).resolve().parent.parent / 'testdata' / 'facing_walls.pex25d'
MAXIMUM_MEMORY_BYTES: Final[int] = 2 * 1024 ** 3
SOLVER_TIMEOUT_SECONDS: Final[float] = 300

FARADS_PER_INVERSE_GAP_UM: Final[float] = epsilon_0 * 1e-6 * 2.0 * (3.9 * 0.5 + 1.0 * 1.5)
C_GND_A: Final[float] = FARADS_PER_INVERSE_GAP_UM / 1.0
C_A_B: Final[float] = FARADS_PER_INVERSE_GAP_UM / 2.0

# Finite elements of any size and order represent a linear potential between plane walls exactly, so
# neither the mesh nor fringing adds an error. What remains is the linear solver, which stops at a
# relative residual of 1e-8. The tolerance leaves a factor of 100 for the conditioning of its system.
RELATIVE_TOLERANCE: Final[float] = 1e-6


@pytest.mark.native
def test_native_run_gives_the_exact_capacitances_between_facing_walls(tmp_path: Path):
    from kpex import pex25d
    from kpex.calibration.resource_limits import check_memory_limit
    from kpex.common.capacitance_evaluation import charge_rows
    from kpex.common.field_solver_run import collect_run_case, execute_run_case, solve_options
    from kpex.field_solver_extraction import FieldSolverSelection, prepare_layout_case
    from kpex.pex25d.accounting import SceneCapacitanceMap
    from kpex.plugin.field_solver_registry import FieldSolverRegistry
    from kpex_protobuf.kpex.result.solver_execution_pb2 import SolverExecution
    from kpex_protobuf.kpex.result.solver_run_pb2 import SolverRunCaseResult

    # Gmsh and Elmer are children of this process, so its limit is theirs, too
    check_memory_limit(maximum_bytes=MAXIMUM_MEMORY_BYTES)

    scene = pex25d.resolve(pex25d.read(str(SCENE_PATH)))
    backend = FieldSolverRegistry().load('kqcircuits')
    options = solve_options(backend, None, jobs=1, threads_per_job=1, solver_timeout_seconds=SOLVER_TIMEOUT_SECONDS)
    solver = backend.solver_identity(backend.default_executable())

    # The steps of kpex extract --field-solver kqcircuits, on a scene instead of a layout
    case = prepare_layout_case(FieldSolverSelection(backend, options, solver), scene, tmp_path,
                               SceneCapacitanceMap(scene))
    checkpoint = execute_run_case(case, solver, tmp_path, options, backend, threading.Event())
    assert checkpoint.execution.status == SolverExecution.SUCCEEDED, checkpoint.execution.diagnostic
    record = SolverRunCaseResult(case_id=case.case_id)
    collect_run_case(backend, case, checkpoint, tmp_path, solver, options, list(case.conductor_ids), record)
    assert record.status == SolverRunCaseResult.COLLECTED, list(record.diagnostics)

    evaluation, = record.evaluations
    names = list(evaluation.native_matrix.conductor_ids)
    assert sorted(names) == ['GND', 'neta', 'netb']
    order = [names.index(name) for name in ('GND', 'neta', 'netb')]
    matrix = charge_rows(evaluation.native_matrix)[np.ix_(order, order)]

    # An absolute budget, as the exact coupling of netb and GND is zero
    budget = RELATIVE_TOLERANCE * C_A_B
    assert matrix == pytest.approx(np.array([
        [C_GND_A, -C_GND_A, 0.0],
        [-C_GND_A, C_GND_A + C_A_B, -C_A_B],
        [0.0, -C_A_B, C_A_B],
    ]), rel=0, abs=budget)
    # Elmer computes both directions independently, and the backend does not symmetrize them
    assert matrix == pytest.approx(matrix.T, rel=0, abs=budget)
    # No charge is lost: the reference is among the conductors, and no flux leaves the domain
    assert matrix.sum(axis=0) == pytest.approx(np.zeros(3), rel=0, abs=budget)
