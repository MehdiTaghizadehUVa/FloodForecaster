# FloodForecaster Data Generation Utilities

This repository contains utilities for generating training data for the FloodForecaster model, including synthetic hydrograph generation and HEC-RAS simulation automation.

**Note**: This is a companion repository for the FloodForecaster model implementation. The main model code is available in the [PhysicsNeMo repository](https://github.com/NVIDIA/modulus) under `examples/weather/flood_modeling/FloodForecaster/`.

## Overview

The data generation utilities provide:

- **Synthetic Hydrograph Generation**: Create synthetic hydrographs from base templates using random scaling factors
- **HEC-RAS Simulation Automation**: Automate batch HEC-RAS simulations with multiple hydrographs
- **Data Extraction**: Extract and format HEC-RAS output data for FloodForecaster training

## Installation

### Requirements

- Python 3.8+
- pandas >= 1.3.0
- numpy >= 1.21.0
- h5py >= 3.0.0

### Optional Dependencies

For HEC-RAS automation (Windows only):
- pywin32 >= 300
- HEC-RAS installed on Windows

Install dependencies:

```bash
pip install -r data_generation/requirements.txt
# For Windows HEC-RAS automation:
pip install pywin32
```

## Usage

### Synthetic Hydrograph Generation

Generate synthetic hydrographs from base templates:

```python
from data_generation.hydrograph_generation import (
    generate_synthetic_hydrographs,
    save_hydrographs,
)
import pandas as pd

# Load base hydrographs
base_df = pd.read_csv("base_hydrographs.txt", delimiter='\t')

# Generate 100 synthetic hydrographs
synthetic_hydrographs = generate_synthetic_hydrographs(
    base_hydrographs=base_df,
    num_synthetic=100,
    scale_range=(0.8, 1.2),
    random_seed=42,
)

# Save to file
save_hydrographs(synthetic_hydrographs, "output/synthetic_hydrographs.txt")
```

### HEC-RAS Simulation Automation

Automate batch HEC-RAS simulations:

```python
from data_generation.hec_ras_automation import run_simulation_batch
from pathlib import Path

project_path = Path("path/to/hec_ras_project")
hydrograph_file = Path("path/to/hydrographs.txt")
save_dir = Path("path/to/output")

run_simulation_batch(
    project_path=project_path,
    hydrograph_file=hydrograph_file,
    save_dir=save_dir,
    prefix="M40",
    start_col=0,
    end_col=99,
    project_file="Flood_GNN.prj",
    u01_file="Flood_GNN.u01",
)
```

**Note**: HEC-RAS automation requires:
- HEC-RAS installed on Windows
- `pywin32` package for COM automation
- HEC-RAS project files (`.prj`, `.u01`) properly configured

The automation functions will:
1. Modify the U01 file with each hydrograph
2. Run HEC-RAS computation
3. Extract results from HDF5 output files
4. Save data in FloodForecaster-compatible format

## Module Documentation

### `data_generation/hydrograph_generation.py`

- `generate_synthetic_hydrographs()`: Generate synthetic hydrographs from base templates
- `save_hydrographs()`: Save hydrographs to a text file

### `data_generation/hec_ras_automation.py`

- `read_hydrographs()`: Read hydrograph data from a text file
- `format_hydrograph_values()`: Format hydrograph values for HEC-RAS U01 file format
- `modify_u01_file()`: Modify HEC-RAS U01 file with new hydrograph data
- `run_hec_ras_simulation()`: Run HEC-RAS simulation using COM automation
- `extract_and_save_data()`: Extract data from HEC-RAS HDF5 output file
- `run_simulation_batch()`: Run batch HEC-RAS simulations for multiple hydrographs

## Output Format

The extracted data follows the FloodForecaster data format:

- **Spatial Mesh Files**: `M40_XY.txt`, `M40_CA.txt`
- **Static Attribute Files**: `M40_CE.txt` (elevation), etc.
- **Dynamic Time-Series Files**: `M40_WD_{t}.txt`, `M40_VX_{t}.txt`, `M40_VY_{t}.txt`
- **Boundary Condition Files**: `M40_US_InF_{t}.txt`

## Project Structure

```
FloodForecaster/
├── data_generation/
│   ├── __init__.py              # Module initialization
│   ├── hydrograph_generation.py # Synthetic hydrograph generation
│   ├── hec_ras_automation.py    # HEC-RAS simulation automation
│   └── requirements.txt         # Python dependencies
├── README.md                     # This file
└── .gitignore                   # Git ignore rules
```

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This work is licensed under the Apache License 2.0. See LICENSE file for details.

## Contact

For questions, feedback, or collaborations:

- **Mehdi Taghizadeh** – <jrj6wm@virginia.edu>
- **Zanko Zandsalimi** – <mfx2uq@virginia.edu>
- **Mohammad Amin Nabian** – <mnabian@nvidia.com>
- **Jonathan L. Goodall** – <jlg7h@virginia.edu>
- **Negin Alemazkoor** (Corresponding Author) – <na7fp@virginia.edu>

## Citation

If you use these utilities in your research, please cite the FloodForecaster paper:

```bibtex
@article{taghizadeh2025floodforecaster,
  title     = {FloodForecaster: A domain-adaptive geometry-informed neural operator framework for rapid flood forecasting},
  author    = {Taghizadeh, Mehdi and Zandsalimi, Zanko and Nabian, Mohammad Amin and Goodall, Jonathan L. and Alemazkoor, Negin},
  journal   = {Journal of Hydrology},
  volume    = {664},
  pages     = {134512},
  year      = {2026},
  publisher = {Elsevier},
  doi       = {10.1016/j.jhydrol.2025.134512},
  url       = {https://doi.org/10.1016/j.jhydrol.2025.134512}
}
```
