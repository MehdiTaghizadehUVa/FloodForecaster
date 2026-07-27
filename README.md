# FloodForecaster Data Generation Utilities

Utilities for generating synthetic inflow hydrographs, running HEC-RAS plans through Windows COM automation, and exporting HEC-RAS results in the file contract consumed by FloodForecaster.

The model and training pipeline live in the [PhysicsNeMo FloodForecaster example](https://github.com/MehdiTaghizadehUVa/modulus/tree/main/examples/weather/flood_modeling/flood_forecaster).

The HEC-RAS source and target-domain projects used by this generator are
archived on Zenodo: [FloodForecaster HEC-RAS Projects](https://doi.org/10.5281/zenodo.21631205).

## Requirements

- Python 3.8 or newer
- NumPy, pandas, and h5py
- HEC-RAS 6.5 and pywin32 for simulation automation on Windows

Install the Python dependencies with:

```bash
python -m pip install -r data_generation/requirements.txt
```

Extraction from an existing HDF file works without HEC-RAS or pywin32 on non-Windows systems.

## Hydrograph Generation

Input hydrographs are a table of shape `(T, R)`: rows are time steps and each named column is one hydrograph run. Column names become run identifiers and may contain letters, numbers, periods, underscores, and hyphens.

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

Generation uses a local NumPy random generator, so a seed is reproducible without modifying global NumPy random state. Inputs and generated files are validated as numeric and finite.

## Batch Simulation

Run HEC-RAS once for each selected hydrograph column:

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

`start_col` is inclusive and `end_col` is exclusive. `end_col=None` runs all remaining columns.

The batch runner:

1. Reads `Current Plan=pNN` from the project and targets `<project>.pNN.hdf`.
2. Replaces exactly the declared `Flow Hydrograph` values in the U01 file.
3. Runs the current plan and waits for completion.
4. Appends each successful run directly to `flood_forecaster.h5` without
   writing intermediate feature text files.
5. Restores the original U01 file even when a run fails.
6. Writes `computation_times.txt` with run IDs, elapsed time, success, and error details.

All selected runs are attempted. By default, the function raises a summary `RuntimeError` after cleanup if any run failed. Set `raise_on_failure=False` to inspect and handle the returned DataFrame without raising. The HEC-RAS project is modified during computation, so use a working copy when source project files must remain immutable.

If the HDF contains multiple 2D flow areas or multiple plausible inflow boundaries, pass `flow_area_name` or `inflow_boundary_name` explicitly rather than relying on discovery.

## Existing HDF Extraction

An already computed current-plan HDF can be exported without running COM:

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

Native HDF5 is the default batch format. For `N` reference cells, `T` output
time steps, and run ID `<run_id>`, one `flood_forecaster.h5` file contains:

| HDF5 path | Shape | Meaning |
| --- | --- | --- |
| `/geometry` | `(N, 2)` | Unit-box cell coordinates used by GINO |
| `/static` | `(N, C_static)` | Ordered static model features |
| `/cell_area` | `(N,)` | Cell area for physical metrics and plots |
| `/runs/<run_id>/dynamic` | `(T, N, 3)` | `[WD, VX, VY]` state history |
| `/runs/<run_id>/boundary` | `(T, 1)` | Compact upstream inflow history |
| `/splits/train` | `(R,)` strings | Run IDs assigned to the training split |
| `/splits/test` | `(R,)` strings | Run IDs assigned to the rollout split |

Shared arrays are written once. Repeating an existing run ID replaces that run
and does not duplicate its split entry. Use `split_name="test"` when generating
rollout data. Set `output_format="text"` explicitly only when the legacy flat
text contract is required.

Geometry and HEC-RAS cell arrays can include unused allocated rows. The exporter uses the `Cell Points` count as the reference mesh, slices all per-cell fields to that count, and validates shape and finiteness on the exported cells. For the included M40 source project used in validation, `N=9,953` and `T=94`.

## Testing

Run the unit and integration-fixture suite from the repository root:

```bash
python -m unittest discover -s tests -v
```

The tests cover deterministic generation, fixed-width U01 formatting, atomic
U01 replacement/restoration, native HDF5 schema and idempotence, legacy text
output, plan discovery, failure reports, and COM cleanup with a mocked controller.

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

The reusable project dataset is available at
[https://doi.org/10.5281/zenodo.21631205](https://doi.org/10.5281/zenodo.21631205).

```bibtex
@article{taghizadeh2025floodforecaster,
  title     = {FloodForecaster: A domain-adaptive geometry-informed neural operator framework for rapid flood forecasting},
  author    = {Taghizadeh, Mehdi and Zandsalimi, Zanko and Nabian, Mohammad Amin and Goodall, Jonathan L. and Alemazkoor, Negin},
  journal   = {Journal of Hydrology},
  volume    = {664},
  pages     = {134512},
  year      = {2026},
  publisher = {Elsevier},
  doi       = {10.1016/j.jhydrol.2025.134512}
}
```
