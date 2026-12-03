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

"""Generate plugin-owned messages using the matching core schema checkout."""

import argparse
from pathlib import Path
import re
import tempfile

import grpc_tools
from grpc_tools import protoc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--core-protos', required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as temporary:
        status = protoc.main(['protoc', f'--proto_path={root / "protos"}',
                              f'--proto_path={args.core_protos}',
                              f'--proto_path={Path(grpc_tools.__file__).parent / "_proto"}',
                              f'--python_out={temporary}', 'kpex/kqcircuits/calibration.proto'])
        if status:
            return status
        source = (Path(temporary) / 'kpex/kqcircuits/calibration_pb2.py').read_text(encoding='utf-8')
        source = re.sub(r'^from (kpex(?:\.\w+)*) import ', r'from kpex_protobuf.\1 import ',
                        source, flags=re.MULTILINE)
        source = source.replace("'kpex.kqcircuits.calibration_pb2'", "'klayout_pex_plugins.kqcircuits.protobuf.calibration_pb2'")
        schema = (root / 'protos/kpex/kqcircuits/calibration.proto').read_text(encoding='utf-8')
        license_block = schema.split('syntax =', 1)[0]
        source = '\n'.join('#' + line[2:] for line in license_block.splitlines()) + '\n' + source
        output = root / 'src/klayout_pex_plugins/kqcircuits/protobuf/calibration_pb2.py'
        output.parent.mkdir(exist_ok=True)
        output.write_text(source, encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
