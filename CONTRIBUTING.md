# Contributing

This project lives in the [Self-made](https://github.com/NoelKhan) monorepo, and this public repository is a copy of one
folder. Pull requests are welcome here. Accepted changes are applied upstream in Self-made and synced back, so your commit
may show up with a different hash.

Before opening a PR, run `bash ci/run.sh`. It needs no network and installs nothing.

- Standard library only, Python 3.9 or later, and it must keep working on Linux, macOS and Windows.
- A change in behaviour needs a test. `tests/test_standalone.py` runs the tool against real throwaway repositories, with
  real pushes.
- `ci/lib.sh` is a copy of `templates/ci-lib.sh`: edit the template, then copy it.
