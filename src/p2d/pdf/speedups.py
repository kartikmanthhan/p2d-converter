"""The optional compiled image-codec kernels (`p2d._speedups`), or None.

The pure-Python decoders are complete on their own; when the C module was built, their hot loops
run there instead. Setting P2D_PURE_PYTHON=1 in the environment ignores the C module.
"""
import os

_c = None
if not os.environ.get("P2D_PURE_PYTHON"):
    try:
        from .. import _speedups as _c  # noqa: F401 (re-exported)
    except ImportError:
        pass
