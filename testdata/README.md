# Scene fixture

`two_nets.pex25d` is the hand-written fixture from
[`kpex-plugin-gmsh` at `f170951`](https://github.com/iic-jku/kpex-plugin-gmsh/blob/f170951/testdata/two_nets.pex25d),
under GPL-3.0-or-later.

It contains two named nets, a floating conductor, a via, a ground plane and nested
conformal dielectrics. Its dimensions are synthetic and small enough that the expected
prism volumes in `tests/test_model.py` can be computed by hand. It is not a PDK
calibration reference.
