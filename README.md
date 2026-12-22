# kpex-plugin-kqcircuits

Exports [KPEX](https://iic-jku.github.io/kpex-website/) `PEX25D` scenes as
[KQCircuits](https://iqm-finland.github.io/KQCircuits/) capacitance simulations for
`Gmsh` and `Elmer`.

The route is:

```text
resolved PEX25D scene → KQCircuits simulation script → Gmsh/Elmer run
```

The motivation is access to the `KQCircuits` simulation workflow, including its
mesh-refinement controls. This is an alternative to the existing
[`kpex-plugin-elmer`](https://github.com/iic-jku/kpex-plugin-elmer).
It does not depend on that plugin or copy its mesher.

## Export

```bash
pex25d export testdata/two_nets.pex25d --to kqcircuits --out-dir output_kqcircuits
```

This writes three files, with the default prefix `KQCircuits_`:

| File | Content |
|---|---|
| `KQCircuits_sim.py` | Script with `PEX25DGdsSimulation`, a `GdsSimulation` subclass, and the `export_elmer` call |
| `KQCircuits_geometry.gds` | One GDS layer per prism; the database unit is the scene grid |
| `KQCircuits_excitations.json` | Net or floating body of each excitation |

### Run the script

The export itself needs neither `KQCircuits` nor `Elmer`. The generated script needs
`KQCircuits` 4.9.20 or later, the first release with `GdsSimulation`. On an older
version it stops with a message that names the version it found.

`export_elmer` copies the Elmer run scripts of `KQCircuits`, which only its source tree
has. Install `KQCircuits` from source, as described in the
[KQCircuits developer setup](https://iqm-finland.github.io/KQCircuits/developer/setup.html).
Or install it from [PyPI](https://pypi.org/project/kqcircuits/) with the packages that
the run scripts import, and set `KQC_ROOT_PATH` to a source tree of the same version:

```bash
python -m pip install 'kqcircuits[sim]==4.9.20'
git clone --depth 1 --branch v4.9.20 https://github.com/iqm-finland/KQCircuits.git
export KQC_ROOT_PATH=$PWD/KQCircuits
```

Run the script with a Python that has `KQCircuits`, then the Elmer script it prints:

```bash
cd output_kqcircuits
python KQCircuits_sim.py      # writes the Elmer simulation into KQCircuits_elmer/
KQCircuits_elmer/simulation.sh
```

The capacitance matrix is in `KQCircuits_elmer/<cell>_project_results.json`.
Row and column `n` belong to excitation `n`, as listed in `KQCircuits_excitations.json`.

Each run replaces `KQCircuits_elmer/`. If the old directory cannot be removed, the
script stops with the reason.

### Geometry

The solids come from KPEX `occupied_scene_solids`, which grows them as the FasterCap
export does. Each is made of prisms, which are polygon regions between two heights:

- Ground plane, metals and vias are `pec` conductors.
- Simple dielectrics are bands across the domain.
- Conformal dielectrics are grown around the root of their `WRAPS` chain, plus a
  slab on the field.
- The background fills the rest of the domain.

KPEX also applies the PEX25D occupancy rule: conductors first, then the dielectrics
in the order of the resolved scene, so the innermost film wins. The prisms only
touch, so the `KQCircuits` overlap rule never applies. The exporter merges the
conductor prisms per layer and excitation.

The model spans the scene domain laterally. Vertically it encloses every solid
and the domain, so a domain never cuts a solid. A scene needs a ground plane and
a background dielectric. Conductors outside the domain are rejected.

A scene without `DOMAIN_BOX` or `DOMAIN_MARGIN` gets the `field_margin_um`
option, 8 µm by default as for FasterCap, around its finite geometry. It is
rounded up to whole grid units and applied on both sides in X and Y, and in Z
only above the highest solid. A scene without finite geometry then has nothing
to bound and is rejected.

### Electrical identity

Excitation 0 is the ground net: the ground plane and every conductor on its net.
The other nets and `FLOATING` conductors get excitations 1, 2, … in the order in
which their first conductor with geometry appears in the scene. A net or floating
conductor without geometry, for example one with only a zero-width box, gets no
excitation, so the matrix has no empty row or column. The generated simulation
assigns these excitations directly. It does not let `KQCircuits` derive them from
ports and connectivity, so a net with separate pieces stays one excitation.

Supported scene capabilities: `ground-cutouts` and `electrical-identity`.
Scenes that require `capacitance-accounting` are rejected before anything is
written. Terminals and resistance data are not used.

### Mesh refinement

The script refines the mesh on every sidewall interface, where a dielectric prism
touches a conductor prism only from the side. Such a pair has overlapping height
ranges and a common polygon edge of positive length. Pairs that meet only at a
top or bottom face, an edge or a corner are not refined.

Each interface gets a `KQCircuits` `mesh_size` entry
`'<conductor>&<dielectric>': SIDE_MESH_SIZE`. The default `SIDE_MESH_SIZE` is
`[s, s, 0.5]`: element size, expansion distance and slope, with `s` equal to
1/100 of the perimeter of the bounding box of the conductor geometry in µm. The
conductor geometry is every conductor and ground cutout, but not the ground plane
itself, which spans the domain. So neither the domain nor `field_margin_um` changes
`s`. A scene with neither conductors nor cutouts has no sidewall to refine and uses
the domain's perimeter. This is a starting point. Tune `SIDE_MESH_SIZE` or single
entries of `MESH_SIZE` in the script.

### Options

| Option | Content |
|---|---|
| `solution` | Keyword arguments of `ElmerCapacitanceSolution`, for example `mesh_size` and `p_element_order` |
| `workflow` | Workflow dictionary of `export_elmer`, over the default `{"run_klayout_gui": false}` |
| `field_margin_um` | Margin in µm for a scene without domain, default `8`; also set by `--field-margin` |

```bash
pex25d export scene.pex25d --to kqcircuits --out-dir out \
  --option 'solution={"mesh_size": {"global_max": 0.1}}' \
  --option 'workflow={"elmer_n_processes": 8}'
```

The exporter accepts JSON-like values: `None`, bools, finite numbers, strings,
lists, tuples and mappings with string keys. It writes them as plain Python
literals, so an `IntEnum` member, a named tuple or a `defaultdict` from a Python
caller becomes its built-in value. `KQCircuits` checks the names and values when
the script runs. Entries of `solution` `mesh_size` add to the sidewall refinement
and take precedence over it. Away from the sidewalls the mesh
comes from `KQCircuits` and is usually far too coarse for micrometre-scale
geometry. Set `global_max` and check that the result converges.

## Install for development

Use Python `3.12` or later and Poetry `2`:

```bash
poetry install
poetry run pex25d exporters
```

The exporter list includes `kpex-plugin-kqcircuits:kqcircuits`.
Discovery and factory construction import neither `KLayout` nor `KQCircuits`.
The plugin does not declare a `KQCircuits` dependency; only the generated script needs it.

## Check changes

```bash
poetry run pytest
KQCIRCUITS_PYTHON=/path/to/kqc/python poetry run pytest   # also run the generated script
# with KQCircuits from PyPI, also set KQC_ROOT_PATH, see Run the script
poetry run pytest -m native                              # run the field-solver backend, see below
poetry build
poetry run twine check --strict dist/*
```

Tests cover registration through the real KPEX registry, lazy loading, coexistence
with other namespace packages, written files and the CLI. Prism volumes are checked
against values computed by hand from `testdata/two_nets.pex25d`. Failed exports
must preserve inputs and existing files. The generated script also runs against
stand-ins for the `KQCircuits` 4.9.19 and 4.9.20 modules it imports. They check its
version message, the arguments it passes to `export_elmer` and the replacement of its
output directory. With `KQCIRCUITS_PYTHON` set, a test runs the
generated script with a real `KQCircuits` and compares the simulation it exports with
the layer table.

The `native` test runs the field-solver backend with `KQCircuits`, `Gmsh` and `Elmer`, from
preparation to collection. It compares the capacitance matrix of `testdata/facing_walls.pex25d`
with the exact solution, a uniform field between plane walls. So it checks permittivities,
length units and the assignment of the conductors, but neither fringing fields nor the mesh
refinement needed for them. It starts only within a `Linux` control group that limits memory to
at most 2 GiB and allows no swap; the CI job `native` shows how to create one with `systemd-run`.

`klayout_pex_plugins` is an implicit namespace. Do not add an `__init__.py` at that
level: it would interfere with sibling plugins. Only the `kqcircuits` child package
belongs to this distribution.

## Migration

Moving from `klayout-pex-plugin-kqcircuits`? Install the renamed plugins in a fresh
environment with `kpex>=0.13.0` to avoid registering the same exporters twice.

## Compatibility and licence

- `kpex>=0.13.0,<1`
- Generated script: `KQCircuits>=4.9.20` with its source tree; see [Run the script](#run-the-script)
- Plugin API `v1` is provisional and may change before it is declared stable
- GPL-3.0-or-later, matching the existing KPEX plugins; see [LICENSE](https://github.com/iic-jku/kpex-plugin-kqcircuits/blob/main/LICENSE)

## Calibration runs

The field-solver backend, registered as `kqcircuits` in `kpex.field_solvers.v1`,
requires the KPEX development sources until the next KPEX release. Install KQCircuits
`4.9.20` or later and Gmsh in the Python environment used for export, and make
`ElmerGrid` and `ElmerSolver` available on `PATH`. `KQCIRCUITS_PYTHON` can select
a separate Python interpreter for KQCircuits.

```sh
kpex calibrate solve --manifest overlap-patterns/manifest.json \
  --solver kqcircuits --solver-options kqcircuits-controls.pb.json \
  --jobs 1 --threads-per-job 1 --solver-timeout-seconds 900 \
  --out-dir overlap-kqcircuits
kpex calibrate collect --manifest overlap-kqcircuits/manifest.json \
  --out-dir overlap-kqcircuits-collected
```

`kqcircuits-controls.pb.json` is a complete protobuf `CalibrationControls` message:

```json
{
  "meshSizeSidewallUm": 0.6,
  "meshSizeMaxUm": 3.0,
  "meshScale": 1.0,
  "polynomialOrder": 2,
  "outerBoundary": "ZERO_NORMAL_FLUX",
  "linearSolverTolerance": 1e-8,
  "linearSolverMaxIterations": 500
}
```

- `meshScale` changes both mesh lengths together, retaining their ratio
- Linear-tolerance refinement requires the exact same mesh and unchanged remaining controls
- Domain-margin refinement changes the prepared scene, independently of mesh and linear tolerance
- The initial backend uses one non-adaptive mesh per run, with polynomial orders `1`, `2` or `3`
- The finite exterior has zero normal flux; every conductor, including the reference conductor, is excited in turn

Elmer's unsymmetrized lumped coefficients are converted to a Maxwell capacitance
matrix of all conductors, the reference included, preserving directed entries and
signed numerical residues. Calibration selects the measured submatrix. The saved
`DISCRETE_REACTION` derivation identifies charges obtained from the assembled
finite-element equations. Those reactions can closely agree with a field-energy
matrix without independently checking the electric-field integration at conductor
surfaces. Collection therefore succeeds, but qualification rejects reaction-only
evidence until independent surface-charge evidence is supplied. This backend does
not yet produce an accepted calibration fit.

The native mesh, terminal mapping, controls, executable identity and output remain
available for offline collection. No KQCircuits, Gmsh or Elmer installation is
needed to reread saved results. See the [Elmer Models Manual](https://ftp.csc.fi/pub/files/index/elmer/doc/ElmerModelsManual.pdf)
for the electrostatics solver and the
[Elmer Solver Manual](https://ftp.csc.fi/pub/files/index/elmer/doc/ElmerSolverManual.pdf)
for constraint-mode fluxes.

Run exploratory studies inside a verified hard memory limit with swap disabled.
The CLI timeout does not impose a memory limit. Use one job and one thread, retain
a process-tree memory guard, and keep the same guard active during mesh preparation.

To regenerate the committed plugin messages:

```sh
python scripts/generate_protobuf.py --core-protos ../kpex/protos
```

## Acknowledgements

This project is funded by the JKU/SAL [IWS Lab](https://research.jku.at/de/projects/jku-lit-sal-intelligent-wireless-systems-lab-iws-lab/), a collaboration of [Johannes Kepler University](https://jku.at) and [Silicon Austria Labs](https://silicon-austria-labs.com).

This project is further funded by the European project [ODE4EC-AMS](https://ode4ec.eu/projects/ams/), which has received funding from the Chips Joint Undertaking (Chips JU) under Grant Agreement No 101252962.

Funded by the European Union. Views and opinions expressed are however those of the author(s) only and do not necessarily reflect those of the European Union or the Chips Joint Undertaking. Neither the European Union nor the granting authority can be held responsible for them.

<p align="center">
  <a href="https://iic.jku.at" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/iic-jku.svg" alt="Johannes Kepler University: Institute for Integrated Circuits and Quantum Computing" width="300"/>
  </a>
  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://silicon-austria-labs.com" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/silicon-austria-labs-logo.svg" alt="Silicon Austria Labs" width="300"/>
  </a>
</p>

<p align="center">
  <a href="https://ode4ec.eu/projects/ams/" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/eu-cofunded.svg" alt="Co-funded by the European Union" width="300"/>
  </a>
  &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;
  <a href="https://www.chips-ju.europa.eu" target="_blank">
    <img src="https://github.com/iic-jku/kpex-website/raw/main/figures/funding/chips-ju.png" alt="Chips Joint Undertaking" width="300"/>
  </a>
</p>
