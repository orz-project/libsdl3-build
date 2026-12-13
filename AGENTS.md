# Repository Guide

## Project

This repository builds and verifies a minimal SDL3 shared library for Linux x86_64. The command-line entry point is `python3 -m libsdl3_build`. Build settings live in `build-config.json`, the supported target is described in `targets.json`, and the pinned SDL source snapshot is recorded in `dependencies.json`. Preserve the single supported target, runtime-only archive, and ABI and feature checks unless a task changes them.

## Development

- Run the unit tests with `python3 -m unittest discover -s tests -v`.
- Keep the build usable through its normal CLI commands: `build`, `verify`, `update`, and `container-image`.
- Keep dependencies in the Python standard library unless the project requirements change.
- Preserve atomic updates and rollback behavior when changing source-cache, artifact, checksum, or lock handling.
- When changing build configuration, keep its validation in `libsdl3_build/config.py` consistent with generated-header and API checks in `libsdl3_build/verify.py`.
- Update `README.md` when user-facing commands, artifact naming, or workflow behavior changes.

## Tests

- Test observable behavior and error handling with focused unit tests.
- Prefer temporary directories and local Git fixtures for filesystem and source-cache behavior.
- Mock Docker, compiler, and ELF-inspection commands in unit tests. Use local Git fixtures where source-cache behavior is under test. Avoid live network, host-toolchain, or container-build requirements in the unit-test suite.
- Avoid timing-dependent assertions when synchronization primitives or observable state can verify behavior directly.
