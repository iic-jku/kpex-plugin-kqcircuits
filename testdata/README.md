# Scene fixtures

`two_nets.pex25d` is the hand-written fixture from
[`kpex-plugin-gmsh` at `f170951`](https://github.com/iic-jku/kpex-plugin-gmsh/blob/f170951/testdata/two_nets.pex25d),
under GPL-3.0-or-later.

It contains two named nets, a floating conductor, a via, a ground plane and nested
conformal dielectrics. Its dimensions are synthetic and small enough that the expected
prism volumes in `tests/test_model.py` can be computed by hand. It is not a PDK
calibration reference.

`two_nets_nm.pex25d` is the same scene in nanometres (`UNITS LENGTH nm GRID 1`). Its grid of
1 nm equals the 0.001 µm grid of `two_nets.pex25d`, so both give the same model.

`facing_walls.pex25d` has a ground wall and two nets, all of which span the domain in `y` and `z`.
The field between them is uniform, so `tests/test_native_run.py` can compute the capacitances
exactly. Its dimensions are synthetic, too.
