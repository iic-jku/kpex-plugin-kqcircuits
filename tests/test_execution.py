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

"""Native executable identity and failures stay explicit before any solve."""

from pathlib import Path
import subprocess

import pytest
from kpex.plugin_api.v1.calibration import CalibrationError
from kpex.plugin_api.v1.calibration_artifacts import sha256_file
from klayout_pex_plugins.kqcircuits import execution


@pytest.mark.parametrize('defect', ['none', 'missing', 'ambiguous', 'changed', 'timeout', 'failed'])
def test_elmer_identity_is_verified_before_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, defect: str):
    binary = tmp_path / 'ElmerSolver'
    binary.write_bytes(b'native Elmer executable')
    monkeypatch.setattr(execution.shutil, 'which', lambda value: None if defect == 'missing' else str(binary))
    def run(arguments, **kwargs) -> subprocess.CompletedProcess:
        assert arguments == [str(binary), '--version']
        assert kwargs['timeout'] == 20 and kwargs['encoding'] == 'utf-8'
        if defect == 'timeout':
            raise subprocess.TimeoutExpired(arguments, 20)
        if defect == 'changed':
            binary.write_bytes(b'changed during probe')
        text = 'MAIN: Version: 26.2-test (Rev: test)\n'
        if defect == 'ambiguous':
            text *= 2
        return subprocess.CompletedProcess(arguments, 1 if defect == 'failed' else 0, stdout=text, stderr='')
    monkeypatch.setattr(execution.subprocess, 'run', run)
    if defect == 'none':
        identity = execution.solver_identity('ElmerSolver')
        assert identity.name == 'kqcircuits'
        assert identity.version == '26.2-test'
        assert identity.executable_sha256 == sha256_file(binary)
    else:
        with pytest.raises(CalibrationError):
            execution.solver_identity('ElmerSolver')


@pytest.mark.parametrize('header', ['', '0 1 4\n1\n504 1\n', '4 1 4\n1\n303 4\n', '4 1 4\n2\n504 1\n'])
def test_invalid_mesh_counts_are_not_statistics(tmp_path: Path, header: str):
    (tmp_path / 'mesh.header').write_text(header, encoding='utf-8')
    with pytest.raises(CalibrationError, match='mesh statistics'):
        execution.mesh_statistics(tmp_path)
