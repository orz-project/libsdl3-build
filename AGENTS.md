# Repository Guide

Builds and verifies minimal SDL3 shared libraries for `linux-x64` and `windows-x64` via `python3 -m libsdl3_build` (`build`, `verify`, `update`, `container-image`). See `README.md` for details.

## Rules

- Preserve the supported targets, commands, runtime-only archives, and strict ABI/feature checks unless the task changes them.
- Use only the Python standard library.
- Keep source-cache, artifact, checksum, and lock updates atomic with rollback.
- Keep `libsdl3_build/config.py` validation consistent with `libsdl3_build/verify.py` header and API checks.
- Update `README.md` when commands, artifact naming, or workflow behavior change.

## Tests

- Run `python3 -m unittest discover -s tests -v`.
- Test observable behavior and error handling, using temporary directories and local Git fixtures.
- Mock Docker, compiler, and binary-inspection commands; no network, host toolchain, or container builds.
- Avoid timing-dependent assertions.
