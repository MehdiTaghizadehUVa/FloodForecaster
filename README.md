# FloodForecaster Data Generation Utilities

Utilities for generating synthetic inflow hydrographs, running HEC-RAS plans through
Windows COM automation, and exporting HEC-RAS results in the file contract consumed by
FloodForecaster. This repository contains the data-generation code; model training and
rollout inference are implemented in the companion PhysicsNeMo example.

The model and training pipeline live in the
[PhysicsNeMo FloodForecaster example](https://github.com/MehdiTaghizadehUVa/modulus/tree/main/examples/weather/flood_modeling/flood_forecaster).

The HEC-RAS source and target-domain projects used by this generator are archived on
Zenodo: [FloodForecaster HEC-RAS Projects](https://doi.org/10.5281/zenodo.21631205).

## Requirements

- Python 3.8 or newer
- NumPy, pandas, and h5py
- HEC-RAS 6.5 and pywin32 for simulation automation on Windows

Install the Python dependencies with:

```bash
python -m pip install -r data_generation/requirements.txt
```

Extraction from an existing HEC-RAS HDF file works without HEC-RAS or pywin32 on
non-Windows systems. The default COM program identifier is `RAS65.HECRASController`;
pass `controller_progid` explicitly if a different installed HEC-RAS version exposes
another identifier.

## Hydrograph Generation

Input hydrographs are a table of shape `(T, R)`: rows are time steps and each named
column is one hydrograph run. Column names become run identifiers and may contain
letters, numbers, periods, underscores, and hyphens.

```python
import pandas as pd

from data_generation import generate_synthetic_hydrographs, save_hydrographs

base = pd.read_csv("base_hydrographs.txt", sep="\t")
synthetic = generate_synthetic_hydrographs(
    base_hydrographs=base,
    num_synthetic=100,
    scale_range=(0.8, 1.2),
    random_seed=42,
)
save_hydrographs(synthetic, "output/synthetic_hydrographs.txt")
```

Generation uses a local NumPy random generator, so a seed is reproducible without
modifying global NumPy random state. Inputs and generated files are validated as numeric
and finite.

## Batch Simulation

Run HEC-RAS once for each selected hydrograph column. `project_path` is the directory
containing the project and unsteady-flow files; `project_file` and `u01_file` are file
names relative to that directory.

```python
from pathlib import Path

from data_generation import run_simulation_batch

source_root = Path("path/to/source/domain")
summary = run_simulation_batch(
    project_path=source_root / "Base_Model_M40",
    hydrograph_file="path/to/hydrographs.txt",
    save_dir="path/to/floodforecaster_dataset",
    static_feature_dir=source_root / "Terrain_Features",
    prefix="M40",
    start_col=0,
    end_col=None,
    project_file="Flood_GNN.prj",
    u01_file="Flood_GNN.u01",
    timeout=3600,
    output_format="hdf5",
    dataset_file_name="flood_forecaster.h5",
    split_name="train",
)
```

`start_col` is inclusive and `end_col` is exclusive. `end_col=None` runs all remaining
columns.

For native HDF5 output, `static_feature_dir` must contain the four terrain-derived files
associated with `prefix`: `M40_CS.txt`, `M40_FA.txt`, `M40_A.txt`, and `M40_CU.txt`.
Cell coordinates, cell area, and minimum elevation are read directly from the HEC-RAS
HDF and become the `XY`, `CA`, and `CE` features. Change `prefix` when the project uses
a different naming convention.

The batch runner:

1. Reads `Current Plan=pNN` from the project and targets `<project>.pNN.hdf`.
2. Replaces exactly the declared `Flow Hydrograph` values in the U01 file.
3. Runs the current plan and waits for completion.
4. Appends each successful run directly to `flood_forecaster.h5` without writing
   intermediate feature text files.
5. Restores the original U01 file even when a run fails.
6. Writes `computation_times.txt` with run IDs, elapsed time, success, and error
   details.

All selected runs are attempted. By default, the function raises a summary
`RuntimeError` after cleanup if any run failed. Set `raise_on_failure=False` to inspect
and handle the returned DataFrame without raising. Successfully exported runs remain in
the HDF5 file, so an interrupted batch can be restarted over the missing columns;
exporting an existing run ID replaces that run rather than duplicating it.

The HEC-RAS project and U01 file are modified during computation, although the original
U01 bytes are restored during cleanup. Always run against a working copy when source
project files must remain immutable. Use one writer per `flood_forecaster.h5` file;
concurrent batch writers are not supported.

If the HDF contains multiple 2D flow areas or multiple plausible inflow boundaries, pass
`flow_area_name` or `inflow_boundary_name` explicitly rather than relying on discovery.

## Existing HDF Extraction

An already computed current-plan HDF can be exported without running COM. Pass
`output_format="hdf5"` explicitly because the lower-level extraction function retains
`output_format="text"` as its backward-compatible default:

```python
from data_generation import extract_and_save_data, resolve_plan_hdf_path

hdf_path = resolve_plan_hdf_path(source_root / "Base_Model_M40")
extract_and_save_data(
    hdf5_file=hdf_path,
    identifier="H1",
    save_dir="path/to/floodforecaster_dataset",
    static_feature_dir=source_root / "Terrain_Features",
    prefix="M40",
    output_format="hdf5",
    split_name="train",
)
```

## Output Contract

Native HDF5 is the default batch format. For `N` reference cells, `T` output time steps,
and run ID `<run_id>`, one `flood_forecaster.h5` file contains:

| HDF5 path                 | Shape           | Contents                            |
| ------------------------- | --------------- | ----------------------------------- |
| `/geometry`               | `(N, 2)`        | Unit-box coordinates used by GINO   |
| `/static`                 | `(N, C_static)` | Ordered static model features       |
| `/cell_area`              | `(N,)`          | Cell area for metrics and plots     |
| `/runs/<run_id>/dynamic`  | `(T, N, 3)`     | `[WD, VX, VY]` state history        |
| `/runs/<run_id>/boundary` | `(T, 1)`        | Compact upstream inflow history     |
| `/splits/<split_name>`    | `(R,)` strings  | Run IDs assigned to the named split |

Shared arrays are written once. Repeating an existing run ID replaces that run and does
not duplicate its entry in the selected split. The writer does not choose or randomize
splits: `split_name="train"` records source/target candidate runs, while
`split_name="test"` records rollout runs. Keep run IDs disjoint between named splits to
avoid leakage. The PhysicsNeMo training pipeline further partitions complete runs from
the `train` split into deterministic training and validation subsets. Set
`output_format="text"` explicitly only when the legacy flat-text contract is required.

Geometry and HEC-RAS cell arrays can include unused allocated rows. The exporter uses
the `Cell Points` count as the reference mesh, slices all per-cell fields to that count,
and validates shape and finiteness on the exported cells. For the included M40 source
project used in validation, `N=9,953` and `T=94`.

To use the output with the model repository, place one `flood_forecaster.h5` under each
configured domain root. Source and target training roots must expose `/splits/train`;
the rollout root must expose the split selected by `rollout_data.list_file_name` (the
default `test.txt` selects `/splits/test`).

## Testing

Run the unit and integration-fixture suite from the repository root:

```bash
python -m unittest discover -s tests -v
```

The tests cover deterministic generation, fixed-width U01 formatting, atomic U01
replacement/restoration, native HDF5 schema and idempotence, legacy text output, plan
discovery, failure reports, and COM cleanup with a mocked controller.

The COM tests use a mock controller and do not launch HEC-RAS. A real project smoke run
is therefore still recommended after changing the installed HEC-RAS version, project
geometry, flow-area name, or boundary name.

## Project Structure

```text
FloodForecaster/
|-- data_generation/
|   |-- __init__.py
|   |-- hydrograph_generation.py
|   |-- hec_ras_automation.py
|   `-- requirements.txt
|-- tests/
|   `-- test_data_generation.py
`-- README.md
```

## Citation

When using the published projects, cite both the dataset and the FloodForecaster paper:

```bibtex
@dataset{taghizadeh2026floodforecaster_hecras,
  title     = {FloodForecaster HEC-RAS Projects},
  author    = {Taghizadeh, Mehdi and Zandsalimi, Zanko and Nabian,
               Mohammad Amin and Goodall, Jonathan L. and Alemazkoor, Negin},
  publisher = {Zenodo},
  year      = {2026},
  version   = {1.0.0},
  doi       = {10.5281/zenodo.21631205},
  url       = {https://doi.org/10.5281/zenodo.21631205}
}

@article{taghizadeh2025floodforecaster,
  title     = {FloodForecaster: A domain-adaptive geometry-informed neural
               operator framework for rapid flood forecasting},
  author    = {Taghizadeh, Mehdi and Zandsalimi, Zanko and Nabian,
               Mohammad Amin and Goodall, Jonathan L. and Alemazkoor, Negin},
  journal   = {Journal of Hydrology},
  volume    = {664},
  pages     = {134512},
  year      = {2026},
  publisher = {Elsevier},
  doi       = {10.1016/j.jhydrol.2025.134512}
}
```

## Licensing

Source files in this repository carry the Apache-2.0 SPDX license header. The published
HEC-RAS project dataset is distributed separately under CC BY 4.0; its Zenodo record
includes the license, attribution, terrain provenance, and checksums. The four terrain
rasters in that deposit are derived from public-domain U.S. Geological Survey 3D
Elevation Program data.
