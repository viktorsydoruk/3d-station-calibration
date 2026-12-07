# 3D station calibration

Camera calibration for phenoSeeder 3D stations. A white sphere is moved through
the working volume; the images and matching robot positions are used to estimate
the camera intrinsics, distortion, the robot-to-camera transform, and the nozzle
home position.

Full documentation: [`docs/wiki/Home.md`](docs/wiki/Home.md).

## Install

Requires **Python 3.13 or newer**. The project uses a `src` layout and derives
its version from the Git tags, so install from a clone.

The supported development setup uses [uv](https://docs.astral.sh/uv/):

```powershell
uv sync
uv run 3dsc --version
```

`uv sync` creates `.venv`, installs the package in editable mode, and adds the
`dev` tools (pytest, Ruff, mypy). A uv-managed `.venv` contains **no pip**, so
`python -m pip` fails there with `No module named pip`; use `uv run` or
`uv pip` in that environment instead.

To use pip instead, start from a clean clone and create the environment with an
interpreter that ships pip:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
python -m pip install pytest
```

If your default `python` is older than 3.13, select a newer interpreter, for
example `py -3.14 -m venv .venv`.

There is no version string to edit by hand. Check the installed version with
`uv run 3dsc --version`, or `3dsc --version` in an activated environment.

Create releases with `uv run python scripts/release.py`; see
[Testing and Build](docs/wiki/Testing-and-Build.md#create-a-release). Release
notes are in [`CHANGELOG.md`](CHANGELOG.md).

## Run the folder workflow

A calibration folder contains the images and a `Calibration3DPositions.csv` with
one row per image; see
[Folder Workflow](docs/wiki/Folder-Workflow.md#input-layout) for the required
layout.

```powershell
uv run 3dsc path\to\calibration-folder
```

or, with the environment activated:

```powershell
3dsc path\to\calibration-folder
```

The equivalent module entry point is:

```powershell
python -m station_calibration path\to\calibration-folder
```

Useful options:

```text
--config PATH                    TOML configuration file
--debug                          print detailed progress
--store-debug-images             write analysis/debug images
--load-stored-data / --no-load-stored-data
--subpixel-edges / --no-subpixel-edges
--subpixel-max-n-sigma SIGMA     cap the sub-pixel radius blur correction
--target-observations N
--max-observations N
--bootstrap / --no-bootstrap     nozzle-home uncertainty report
```

The default configuration is packaged as
`station_calibration/resources/config.toml` (in a source checkout:
`src/station_calibration/resources/config.toml`). Command-line options override
individual values from that file.

## Output

The folder workflow writes its results inside the analysis folder:

```text
<analysis folder>/output/CalibrationAllPoints.dat
<analysis folder>/output/calibration_data.yaml
<analysis folder>/debug/                     (failure images; full sets with --store-debug-images)
```

The folder names come from `[general.files]` in the configuration.

`CalibrationAllPoints.dat` is the reusable per-image point cache. If it exists
and `load_stored_data` is enabled, the folder workflow can skip image analysis
and fit the cached observations directly.

## Architecture

```text
src/station_calibration/
├─ cli.py                 folder workflow entry point
├─ atomic.py              atomic text-file replacement
├─ settings.py            TOML-backed settings
├─ models.py              observations, rejections, fit results
├─ session.py             source-agnostic incremental calibration session
├─ service.py             image-bytes/raw arrays -> analysis -> session service
├─ debug.py               debug printout helper
├─ stop.py                count-based stop policy
├─ readiness.py           saturation-based readiness policy
├─ uncertainty.py         residual-bootstrap nozzle uncertainty
├─ vision/
│  ├─ models.py           image observation value objects
│  ├─ io.py               image loading/decoding
│  ├─ detection.py        sphere detection and blur estimation
│  ├─ debug.py            debug-image rendering
│  ├─ analysis.py         single-image and batch analysis
│  └─ geometry.py         image-point geometry helpers
├─ calibration/
│  ├─ initialization.py   initial rotation and parameter packing
│  ├─ model.py            camera model, projection, and unwrapping
│  ├─ fit.py              least-squares camera fit
│  ├─ outliers.py         residual outlier diagnostics
│  ├─ weights.py          whitening for per-observation covariances
│  └─ metrics.py          diagnostics, uncertainty, and reporting
├─ storage/
│  ├─ inputs.py           robot CSV and image discovery
│  ├─ points.py           point-cache serialization
│  └─ results.py          shared calibration-result schema and YAML
├─ processes.py           iterative calibration pipeline
├─ robot.py               robot geometry and nozzle home estimation
├─ support.py             line geometry and parameter uncertainty
├─ plots.py               optional debug/reporting plots
├─ sources/
│  ├─ base.py             source/dataset protocols
│  └─ folder.py           folder source adapter
├─ ice/                   optional Ice adapter, server, client, generated stubs
└─ resources/
   └─ config.toml         default configuration
```

The core rule is that `CalibrationSession` does not depend on the folder layout
or on Ice. A frontend analyzes an image, creates a `CalibrationObservation` (or
an `ImageAnalysisResult` plus robot position), and feeds it to the session. The
session owns fit policy, optional radius filtering, and readiness.

For an incremental frontend, use `CalibrationService`:

```python
from station_calibration import CalibrationService, Settings

settings = Settings(analysis_folder)
service = CalibrationService(settings, fit_every_n=settings.fit_every_n)
service.add_image_bytes(image_bytes, robot_position)
# or, for a frontend that already provides a NumPy image:
service.add_image_array(image_array, robot_position)

if service.is_ready:
    result = service.finish()
```

`add_image_bytes` and `add_image_array` perform the same single-image analysis as
folder mode and feed the result into the shared session. Rejected images are
recorded but do not count toward the readiness count floor. Readiness requires
both the configured minimum count and a stable camera fit; it is advisory, so
the session keeps accepting observations until the caller calls `finish()` (or
aborts).

## Ice frontend (optional)

The Ice frontend lives in `station_calibration.ice`. The production Slice
contracts are in `ice/`, including `CalibrationPhenoseederIcing.ice` and the
shared `CommonPhenoseeder.ice` and `PhytoCommon.ice` definitions; the older
`*_test.ice` files are retained only as a reference for the previous wire
layout. `addData` transports raw camera frames in `Phyto::Common::imageData`,
and the client decodes image files locally before sending them. Regenerate the
stubs with `scripts/generate_ice_stubs.py` after changing any `.ice` file.

Ice is an optional dependency:

```powershell
uv sync --extra ice
```

or, in a pip-enabled environment:

```powershell
python -m pip install -e ".[ice]"
```

Start the server with its deployment config:

```powershell
3dsc-ice-server --config "C:\3DSC\config.toml"
```

The config must contain an absolute procedures root:

```toml
[general]
procedures_root = "C:/ProgramData/3DSC/procedures"
```

Use forward slashes or single-quoted TOML strings for Windows paths. A
double-quoted path with single backslashes fails with
`Unescaped '\' in a string`; see
[Configuration](docs/wiki/Configuration.md#windows-paths-in-toml).

If a procedure does not exist yet, `init` creates its folder and copies the
packaged default config, merging any optional override into that new procedure
default. The expected layout is:

```text
<procedures-root>/<procedure-id>/config.toml
<procedures-root>/<procedure-id>/<YYYYMMDD_HHMM>/config.toml
<procedures-root>/<procedure-id>/<YYYYMMDD_HHMM>/data/
```

The client starts a procedure with `init(procedureId[, configurationfilepath])`.
The optional config path must be absolute and on the server; it is recursively
merged over the procedure default. For an existing procedure, the override
applies only to that run. `init` returns the date folder, so the client can
derive `<returned>/config.toml` and `<returned>/data`. One server process is
sufficient when only one procedure is calibrated at a time. Switching away from
an unfinished procedure is rejected until the client calls `finish()` (force the
final result) or `abort()` (discard the live session).

The server receives images and robot positions over Ice; it does not read them
from the procedure folder. With `archive_sessions = true` (the default), each
session writes compressed TIFF frames at their source dtype and bit depth,
`Calibration3DPositions.csv`, `calibration_result.yaml`, and `session.yaml`
directly into `<date>/data`, so it can be re-analyzed with an updated fitting
procedure later. The result YAML uses the same versioned schema as the folder
workflow; see
[`docs/wiki/Files-and-Outputs.md`](docs/wiki/Files-and-Outputs.md).

See `ice/README.md` for generation details and the wire type layout, and
[`docs/wiki/Deployment.md`](docs/wiki/Deployment.md) for Windows/Raspberry Pi
installation, service autostart, and automatic updates.

Linux note: PyPI does not publish a Linux `zeroc-ice` wheel for 3.8.3. On
Debian/Ubuntu (including Raspberry Pi OS), install `python3-zeroc-ice` from the
official ZeroC APT repository and create the venv with
`--system-site-packages`; do not use the `[ice]` extra there.

## Citation

If you use 3DSC in a publication, cite the concept DOI, which always resolves to
the latest release:

```bibtex
@software{sydoruk2026_3dsc,
  author    = {Sydoruk, Viktor and Fischbach, Andreas},
  title     = {3D Station Calibration (3DSC): sphere-based in-situ
               camera-robot calibration of multi-view imaging stations},
  year      = {2026},
  publisher = {Zenodo},
  doi       = {10.5281/zenodo.24398668},
  url       = {https://doi.org/10.5281/zenodo.24398668}
}
```

The concept DOI `10.5281/zenodo.24398668` covers all versions. To cite the exact
release you used, take the version DOI from its Zenodo record or from the GitHub
release page; for `v2026.12.07.0` it is `10.5281/zenodo.24942378`.

Machine-readable metadata is in [`CITATION.cff`](CITATION.cff), which GitHub
shows under **Cite this repository**. The station frames used for validation are
archived separately at <https://doi.org/10.26165/JUELICH-DATA/WY2JGS>.

## License

This project is licensed under the Apache License 2.0. See `LICENSE`.

The runtime dependencies are permissive, except for ZeroC Ice, which is
GPL-2.0-only with a ZeroC exception permitting combination with Apache-2.0
software. Ice is kept in an optional extra and should not be vendored into the
Apache-2.0 package. See `THIRD_PARTY_NOTICES.md` for details.

## Tests

```powershell
uv run pytest -q
```

If you installed with pip, add pytest first (`python -m pip install pytest`) and
run `python -m pytest -q` in the activated environment.

The suite covers settings, stop policy, the fitting pipeline, the stored-point
regression fixture, single-image analysis, the session, the folder source, and
the optional Ice adapter/client when ZeroC Ice is installed.

For the full local quality gate (Ruff, mypy, branch coverage, pre-commit, and
packaging), see [Testing and Build](docs/wiki/Testing-and-Build.md#local-quality-gate).
