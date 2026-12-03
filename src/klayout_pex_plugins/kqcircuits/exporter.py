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

"""Export a resolved PEX25D scene as a KQCircuits Elmer capacitance simulation script."""

from __future__ import annotations

import math
import os
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any, ClassVar, Dict, FrozenSet, List, Mapping, Optional

from kpex.plugin_api.v1 import ExportError, ExporterUnavailable, SceneCapability, require_scene_capabilities

if TYPE_CHECKING:
    from kpex_protobuf.kpex.pex25d.pex25d_scene_pb2 import PEX25DScene

DEFAULT_WORKFLOW: Mapping[str, Any] = {'run_klayout_gui': False}
"""Exports are often made without a display. KQCircuits 4.9.20 ignores the key, but later versions
open the exported geometry in KLayout unless it is false."""

OPTION_NAMES = ('field_margin_um', 'solution', 'workflow')


def simulation_name(scene: PEX25DScene) -> str:
    source = next((entry.value for entry in scene.metadata if entry.key == 'source_cell'), '')
    return re.sub(r'[^A-Za-z0-9_]', '_', source) or 'pex25d'


def _field_margin_um(options: Mapping[str, Any]) -> Optional[float]:
    """The ``field_margin_um`` option (``pex25d export --field-margin``), or ``None`` if not given."""
    value = options.get('field_margin_um')
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"'field_margin_um' must be a number of micrometres, not {type(value).__name__}")
    if not math.isfinite(value) or value < 0:
        raise ValueError(f"'field_margin_um' must be finite and non-negative, not {value!r}")
    return float(value)


def _plain_literal(value: Any, where: str, enclosing: FrozenSet[int] = frozenset()) -> Any:
    """A copy of a JSON-like value whose ``repr`` is a Python literal, for the generated script.

    Accepts None, bools, ints, finite floats, strings, lists, tuples and mappings with string keys,
    including subclasses such as ``IntEnum`` members, named tuples and ``defaultdict``. Their own
    ``repr`` is no literal, so the copy holds their built-in base values and types instead.
    ``enclosing`` holds the containers that contain ``value``, to reject a cyclic value.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return int.__int__(value)
    if isinstance(value, float):
        number = float.__float__(value)
        if not math.isfinite(number):
            raise ValueError(f'{where} must be finite, not {number!r}')
        return number
    if isinstance(value, str):
        return str.__str__(value)
    if not isinstance(value, (list, tuple, Mapping)):
        raise TypeError(f'{where} must be a number, string, bool, None, list, tuple or mapping, '
                        f'not {type(value).__name__}')
    if id(value) in enclosing:
        raise ValueError(f'{where} contains itself')
    enclosing = enclosing | {id(value)}
    if isinstance(value, Mapping):
        plain: Dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f'{where} keys must be strings, not {key!r}')
            plain[str.__str__(key)] = _plain_literal(item, f'{where}[{key!r}]', enclosing)
        return plain
    items = [_plain_literal(item, f'{where}[{i}]', enclosing) for i, item in enumerate(value)]
    return items if isinstance(value, list) else tuple(items)


def _keyword_arguments(options: Mapping[str, Any], name: str) -> Dict[str, Any]:
    value = options.get(name, {})
    if not isinstance(value, Mapping):
        raise TypeError(f"'{name}' must be a mapping of keyword arguments, not {type(value).__name__}")
    for key in value:
        if not isinstance(key, str) or not key.isidentifier():
            raise ValueError(f"'{name}' keys must be Python identifiers, not {key!r}")
    return _plain_literal(value, f"'{name}'")


class KQCircuitsSceneExporter:
    """Write a KQCircuits ``GdsSimulation`` script that exports an Elmer capacitance simulation.

    The output is the script ``<prefix>sim.py``, the geometry ``<prefix>geometry.gds`` that it
    loads and ``<prefix>excitations.json``, which names the bodies of the capacitance matrix.
    KQCircuits is needed only to run the script, not to export it.

    Options:

    - ``solution``: keyword arguments of KQCircuits ``ElmerCapacitanceSolution``, for example
      ``{"mesh_size": {"global_max": 1.0}, "p_element_order": 2}``
    - ``workflow``: the workflow dictionary of KQCircuits ``export_elmer``, over ``DEFAULT_WORKFLOW``,
      for example ``{"elmer_n_processes": 8}``
    - ``field_margin_um``: for a scene without DOMAIN_BOX or DOMAIN_MARGIN, the margin in µm
      around its finite geometry, applied like a DOMAIN_MARGIN (default 8, as for FasterCap)

    The names and values of ``solution`` and ``workflow`` are checked by KQCircuits when the
    script runs.

    The script refines the mesh on every sidewall interface, where a dielectric prism touches a
    conductor prism only from the side, with ``[s, s, 0.5]`` and s = 1/100 of the perimeter of the
    bounding box of the conductor geometry: the conductors and ground cutouts, not the domain.
    Entries of ``solution["mesh_size"]`` add to these and take precedence.

    The script needs KQCircuits 4.9.20 or later, the first release with ``GdsSimulation``, and
    stops with a message on older versions.
    """

    name: ClassVar[str] = 'kqcircuits'
    default_prefix: ClassVar[str] = 'KQCircuits_'

    @classmethod
    def supported_capabilities(cls) -> FrozenSet[SceneCapability]:
        return frozenset({SceneCapability.GROUND_CUTOUTS, SceneCapability.ELECTRICAL_IDENTITY})

    def export(self,
               scene: PEX25DScene,
               *,
               output_dir_path: str,
               prefix: str = '',
               options: Optional[Mapping[str, Any]] = None) -> List[str]:
        """Write the script, its geometry and excitation map; return the script path first.

        Nothing is written unless the whole scene translates.
        """
        require_scene_capabilities(self, scene, self.name)
        options = options or {}
        unknown = sorted(set(options) - set(OPTION_NAMES))
        if unknown:
            raise ExportError(f"Unknown options for '{self.name}': {', '.join(unknown)}; "
                              f"supported: {', '.join(OPTION_NAMES)}")
        try:
            solution = _keyword_arguments(options, 'solution')
            workflow = {**DEFAULT_WORKFLOW, **_keyword_arguments(options, 'workflow')}
            field_margin_um = _field_margin_um(options)
            if not isinstance(solution.get('mesh_size', {}), Mapping):
                # The script adds these entries to the generated sidewall refinement
                raise TypeError(f"'solution' mesh_size must be a mapping, "
                                f"not {type(solution['mesh_size']).__name__}")
        except (TypeError, ValueError) as exc:
            raise ExportError(f"Invalid options for '{self.name}': {exc}") from exc

        try:
            from .model import DEFAULT_FIELD_MARGIN_UM, build_model
            from .script import write_outputs
        except ImportError as exc:
            # The model also imports the KPEX plugin API and protobuf modules; name what is missing
            if (exc.name or '').split('.')[0] == 'klayout':
                raise ExporterUnavailable(f"The {self.name} exporter needs the KLayout Python package "
                                          f"'klayout': {exc}") from exc
            raise ExporterUnavailable(f"The {self.name} exporter cannot import "
                                      f"'{exc.name or 'its modules'}': {exc}") from exc

        model = build_model(scene, DEFAULT_FIELD_MARGIN_UM if field_margin_um is None else field_margin_um)
        name = simulation_name(scene)
        os.makedirs(output_dir_path, exist_ok=True)
        return write_outputs(model, output_dir=Path(output_dir_path), prefix=prefix or self.default_prefix,
                             title=name, name=name, solution=solution, workflow=workflow)
