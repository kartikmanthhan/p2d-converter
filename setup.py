"""Builds the optional C speedups (p2d._speedups); all other metadata is in pyproject.toml.

The extension is optional: without a compiler the package installs as pure Python. It uses the
stable ABI, so one wheel per platform serves Python 3.12 and later.
"""
import sys

from setuptools import Extension, setup

# the C kernels must give the same floating-point results as the Python ones: no fused multiply-add
flags = [] if sys.platform == "win32" else ["-ffp-contract=off"]

setup(
    ext_modules=[Extension("p2d._speedups", ["src/p2d/_speedups.c"], optional=True, py_limited_api=True,
                           define_macros=[("Py_LIMITED_API", "0x030C0000")], extra_compile_args=flags)],
    options={"bdist_wheel": {"py_limited_api": "cp312"}},
)
