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

The export itself needs neither `KQCircuits` nor `Elmer`. Run the script with a Python
that has `KQCircuits`, then the Elmer script it prints:

```bash
cd output_kqcircuits
python KQCircuits_sim.py      # writes the Elmer simulation into KQCircuits_elmer/
KQCircuits_elmer/simulation.sh
```

The capacitance matrix is in `KQCircuits_elmer/<cell>_project_results.json`.
Row and column `n` belong to excitation `n`, as listed in `KQCircuits_excitations.json`.
The script needs a `KQCircuits` version with `ElmerWorkflow`; it is tested with
`KQCircuits` 4.9.19.

### Geometry

Every scene solid becomes a prism, which is a polygon region between two heights:

- Ground plane, metals and vias are `pec` conductors.
- Simple dielectrics are bands across the domain.
- Conformal dielectrics are grown around the root of their `WRAPS` chain, plus a
  slab on the field, as in the KPEX FasterCap model.
- The background fills the rest of the domain.

The exporter applies the PEX25D occupancy rule itself: conductors first, then the
dielectrics in the order of the resolved scene, so the innermost film wins. The
prisms only touch, so the `KQCircuits` overlap rule never applies.

The model spans the scene domain laterally. Vertically it reaches from the lower
of the domain bottom and the ground plane bottom to the domain top. A scene needs
a ground plane and a background dielectric. Conductors outside the domain are
rejected.

A scene without `DOMAIN_BOX` or `DOMAIN_MARGIN` gets the `field_margin_um`
option, 8 µm by default as for FasterCap, around its finite geometry. It is
applied like a `DOMAIN_MARGIN`: on both sides in X and Y, and in Z only upward
from the top of the ground plane. A scene without finite geometry then has
nothing to bound and is rejected.

### Electrical identity

Excitation 0 is the ground net: the ground plane and every conductor on its net.
The other nets and `FLOATING` conductors get excitations 1, 2, … in the order in
which their first conductor appears in the scene. The generated simulation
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
1/100 of the perimeter of the geometry's bounding box in µm. This is a starting
point. Tune `SIDE_MESH_SIZE` or single entries of `MESH_SIZE` in the script.

### Options

| Option | Content |
|---|---|
| `solution` | Keyword arguments of `ElmerCapacitanceSolution`, for example `mesh_size` and `p_element_order` |
| `workflow` | Keyword arguments of `ElmerWorkflow`, over the default `{"run_klayout_gui": false}` |
| `field_margin_um` | Margin in µm for a scene without domain, default `8`; also set by `--field-margin` |

```bash
pex25d export scene.pex25d --to kqcircuits --out-dir out \
  --option 'solution={"mesh_size": {"global_max": 0.1}}' \
  --option 'workflow={"elmer_n_processes": 8}'
```

The exporter checks that the values are literals. `KQCircuits` checks the names
and values when the script runs. Entries of `solution` `mesh_size` add to the
sidewall refinement and take precedence over it. Away from the sidewalls the mesh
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
poetry build
poetry run twine check --strict dist/*
```

Tests cover registration through the real KPEX registry, lazy loading, coexistence
with other namespace packages, written files and the CLI. Prism volumes are checked
against values computed by hand from `testdata/two_nets.pex25d`. Failed exports
must preserve inputs and existing files. With `KQCIRCUITS_PYTHON` set, a test runs
the generated script and compares the simulation `KQCircuits` exports with the layer table.

`klayout_pex_plugins` is an implicit namespace. Do not add an `__init__.py` at that
level: it would interfere with sibling plugins. Only the `kqcircuits` child package
belongs to this distribution.

## Migration

Moving from `klayout-pex-plugin-kqcircuits`? Install the renamed plugins in a fresh
environment with `kpex>=0.12.0` to avoid registering the same exporters twice.

## Compatibility and licence

- `kpex>=0.12.0,<1`
- Plugin API `v1` is provisional and may change before it is declared stable
- GPL-3.0-or-later, matching the existing KPEX plugins; see [LICENSE](https://github.com/iic-jku/kpex-plugin-kqcircuits/blob/main/LICENSE)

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
