# SPDX-FileCopyrightText: Copyright (c) 2023 - 2025 NVIDIA CORPORATION & AFFILIATES.
# SPDX-FileCopyrightText: All rights reserved.
# SPDX-License-Identifier: Apache-2.0
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

r"""
HEC-RAS automation utilities for flood simulation data generation.

This module provides functions for automating HEC-RAS simulations using
Windows COM automation, including batch processing of multiple hydrographs.
"""

import time
from pathlib import Path
from typing import List, Optional, Tuple, Union

import h5py
import numpy as np
import pandas as pd

try:
    import win32com.client

    HAS_WIN32COM = True
except ImportError:
    HAS_WIN32COM = False


def read_hydrographs(file_path: Union[str, Path]) -> pd.DataFrame:
    r"""
    Read hydrograph data from a text file.

    Parameters
    ----------
    file_path : str or Path
        Path to hydrograph file. File should be whitespace-separated.

    Returns
    -------
    pd.DataFrame
        DataFrame containing hydrograph data. Each column represents
        a hydrograph time series.

    Raises
    ------
    FileNotFoundError
        If the file does not exist.
    ValueError
        If the file cannot be parsed.
    """
    file_path = Path(file_path)
    if not file_path.exists():
        raise FileNotFoundError(f"Hydrograph file not found: {file_path}")

    df = pd.read_csv(file_path, sep=r"\s+")
    return df


def format_hydrograph_values(values: Union[List[float], np.ndarray]) -> List[str]:
    r"""
    Format hydrograph values for HEC-RAS U01 file format.

    Formats values to 8-character strings with proper precision for
    HEC-RAS input file compatibility.

    Parameters
    ----------
    values : List[float] or np.ndarray
        Hydrograph values to format.

    Returns
    -------
    List[str]
        List of formatted 8-character strings, right-aligned.

    Examples
    --------
    >>> values = [1234.567, 89.0123, 0.0001]
    >>> formatted = format_hydrograph_values(values)
    >>> len(formatted[0]) == 8
    True
    """
    formatted_values = []
    for value in values:
        str_value = f"{float(value):.6g}"
        if len(str_value) > 8:
            str_value = str_value[:8]
        formatted_values.append(f"{str_value:>8}")
    return formatted_values


def modify_u01_file(
    u01_file_path: Union[str, Path], new_hydrograph_data: List[str]
) -> None:
    r"""
    Modify HEC-RAS U01 file with new hydrograph data.

    Replaces the flow hydrograph section in a HEC-RAS U01 file with
    new hydrograph data.

    Parameters
    ----------
    u01_file_path : str or Path
        Path to the HEC-RAS U01 file to modify.
    new_hydrograph_data : List[str]
        List of formatted hydrograph data strings to insert. Each string
        should contain up to 10 values (80 characters total).

    Raises
    ------
    FileNotFoundError
        If the U01 file does not exist.
    ValueError
        If the 'Flow Hydrograph=' line is not found in the file.
    OSError
        If the file cannot be read or written.
    """
    u01_file_path = Path(u01_file_path)
    if not u01_file_path.exists():
        raise FileNotFoundError(f"U01 file not found: {u01_file_path}")

    with open(u01_file_path, "r", encoding="utf-8") as file:
        lines = file.readlines()

    hydrograph_start_idx = None
    for i, line in enumerate(lines):
        if "Flow Hydrograph=" in line:
            hydrograph_start_idx = i + 1
            break

    if hydrograph_start_idx is None:
        raise ValueError(
            f"'Flow Hydrograph=' line not found in U01 file: {u01_file_path}"
        )

    hydrograph_end_idx = hydrograph_start_idx + len(new_hydrograph_data)
    lines[hydrograph_start_idx:hydrograph_end_idx] = new_hydrograph_data

    with open(u01_file_path, "w", encoding="utf-8") as file:
        file.writelines(lines)


def run_hec_ras_simulation(
    project_path: Union[str, Path],
    project_file: str = "Flood_GNN.prj",
    timeout: Optional[float] = None,
    check_interval: float = 5.0,
) -> Tuple[float, bool]:
    r"""
    Run HEC-RAS simulation using COM automation.

    Opens a HEC-RAS project, runs the current plan computation, and waits
    for completion.

    Parameters
    ----------
    project_path : str or Path
        Path to the HEC-RAS project directory.
    project_file : str, optional, default="Flood_GNN.prj"
        Name of the HEC-RAS project file.
    timeout : float, optional
        Maximum time to wait for computation in seconds. If None, waits
        indefinitely.
    check_interval : float, optional, default=5.0
        Interval in seconds between computation status checks.

    Returns
    -------
    Tuple[float, bool]
        Tuple of (computation_time, success) where computation_time is in
        seconds and success indicates if computation completed successfully.

    Raises
    ------
    ImportError
        If win32com is not available (Windows-only).
    FileNotFoundError
        If the project file does not exist.
    RuntimeError
        If the computation fails or times out.

    Note
    ----
    This function requires HEC-RAS to be installed and the win32com library
    for Windows COM automation. It will only work on Windows systems.
    """
    if not HAS_WIN32COM:
        raise ImportError(
            "win32com is required for HEC-RAS automation. "
            "This functionality is only available on Windows."
        )

    project_path = Path(project_path)
    project_file_path = project_path / project_file

    if not project_file_path.exists():
        raise FileNotFoundError(f"Project file not found: {project_file_path}")

    hec_ras = win32com.client.Dispatch("RAS65.HECRASController")
    hec_ras.Project_Open(str(project_file_path))

    start_time = time.time()
    hec_ras.Compute_CurrentPlan(None, None, False)

    elapsed_time = 0.0
    while True:
        if hec_ras.Compute_Complete() == 1:
            computation_time = time.time() - start_time
            hec_ras.Project_Close()
            hec_ras.QuitRAS()
            return computation_time, True

        time.sleep(check_interval)
        elapsed_time += check_interval

        if timeout is not None and elapsed_time > timeout:
            hec_ras.Project_Close()
            hec_ras.QuitRAS()
            raise RuntimeError(
                f"HEC-RAS computation timed out after {timeout:.1f} seconds"
            )


def extract_and_save_data(
    hdf5_file: Union[str, Path],
    identifier: str,
    save_dir: Union[str, Path],
    prefix: str = "M40",
    save_geometry: bool = True,
    float_format: str = "%.9f",
) -> None:
    r"""
    Extract data from HEC-RAS HDF5 output file and save in text format.

    Extracts geometry, time series, and boundary condition data from HEC-RAS
    HDF5 output files and saves them in FloodForecaster-compatible text format.

    Parameters
    ----------
    hdf5_file : str or Path
        Path to HEC-RAS HDF5 output file.
    identifier : str
        Identifier for this simulation (e.g., 'T1', 'T2').
    save_dir : str or Path
        Directory to save extracted data files.
    prefix : str, optional, default="M40"
        Prefix for output file names.
    save_geometry : bool, optional, default=True
        Whether to save geometry files (XY, CA, CE, etc.).
    float_format : str, optional, default="%.9f"
        Format string for floating-point values in output files.

    Raises
    ------
    FileNotFoundError
        If the HDF5 file does not exist.
    OSError
        If files cannot be written.
    """
    hdf5_file = Path(hdf5_file)
    if not hdf5_file.exists():
        raise FileNotFoundError(f"HDF5 file not found: {hdf5_file}")

    save_dir = Path(save_dir)
    save_dir.mkdir(parents=True, exist_ok=True)

    with h5py.File(hdf5_file, "r") as f:
        # Extract geometry data
        if save_geometry:
            xy_path = (
                "Results/Unsteady/Output/Output Blocks/"
                "Base Output/Unsteady Time Series/2D Flow Areas/"
                "M40/Geometry/2D Flow Area Points/Coordinates"
            )
            if xy_path in f:
                xy_data = np.array(f[xy_path])
                np.savetxt(
                    save_dir / f"{prefix}_XY.txt",
                    xy_data,
                    fmt=float_format,
                    delimiter="\t",
                )

            ca_path = (
                "Results/Unsteady/Output/Output Blocks/"
                "Base Output/Unsteady Time Series/2D Flow Areas/"
                "M40/Geometry/2D Flow Area Cells/Cell Areas"
            )
            if ca_path in f:
                ca_data = np.array(f[ca_path])
                np.savetxt(
                    save_dir / f"{prefix}_CA.txt",
                    ca_data,
                    fmt=float_format,
                    delimiter="\t",
                )

            ce_path = (
                "Results/Unsteady/Output/Output Blocks/"
                "Base Output/Unsteady Time Series/2D Flow Areas/"
                "M40/Geometry/2D Flow Area Cells/Cell Elevation"
            )
            if ce_path in f:
                ce_data = np.array(f[ce_path])
                np.savetxt(
                    save_dir / f"{prefix}_CE.txt",
                    ce_data,
                    fmt=float_format,
                    delimiter="\t",
                )

        # Extract time series data
        time_series_path = (
            "Results/Unsteady/Output/Output Blocks/"
            "Base Output/Unsteady Time Series/2D Flow Areas/"
            "M40/Depth"
        )
        if time_series_path in f:
            depth_data = np.array(f[time_series_path])
            n_timesteps = depth_data.shape[0]

            for t in range(n_timesteps):
                np.savetxt(
                    save_dir / f"{prefix}_WD_{t}.txt",
                    depth_data[t, :],
                    fmt=float_format,
                    delimiter="\t",
                )

        # Extract velocity data
        velocity_x_path = (
            "Results/Unsteady/Output/Output Blocks/"
            "Base Output/Unsteady Time Series/2D Flow Areas/"
            "M40/Velocity X"
        )
        if velocity_x_path in f:
            vx_data = np.array(f[velocity_x_path])
            n_timesteps = vx_data.shape[0]

            for t in range(n_timesteps):
                np.savetxt(
                    save_dir / f"{prefix}_VX_{t}.txt",
                    vx_data[t, :],
                    fmt=float_format,
                    delimiter="\t",
                )

        velocity_y_path = (
            "Results/Unsteady/Output/Output Blocks/"
            "Base Output/Unsteady Time Series/2D Flow Areas/"
            "M40/Velocity Y"
        )
        if velocity_y_path in f:
            vy_data = np.array(f[velocity_y_path])
            n_timesteps = vy_data.shape[0]

            for t in range(n_timesteps):
                np.savetxt(
                    save_dir / f"{prefix}_VY_{t}.txt",
                    vy_data[t, :],
                    fmt=float_format,
                    delimiter="\t",
                )

        # Extract boundary conditions
        inflow_path = (
            "Results/Unsteady/Output/Output Blocks/"
            "Base Output/Unsteady Time Series/Boundary Conditions/"
            "Upstream/Inflow"
        )
        if inflow_path in f:
            inflow_data = np.array(f[inflow_path])
            n_timesteps = inflow_data.shape[0]

            for t in range(n_timesteps):
                np.savetxt(
                    save_dir / f"{prefix}_US_InF_{t}.txt",
                    inflow_data[t, :],
                    fmt=float_format,
                    delimiter="\t",
                )


def run_simulation_batch(
    project_path: Union[str, Path],
    hydrograph_file: Union[str, Path],
    save_dir: Union[str, Path],
    prefix: str = "M40",
    start_col: int = 0,
    end_col: Optional[int] = None,
    project_file: str = "Flood_GNN.prj",
    u01_file: str = "Flood_GNN.u01",
    timeout: Optional[float] = None,
    save_computation_times: bool = True,
) -> None:
    r"""
    Run batch HEC-RAS simulations for multiple hydrographs.

    Processes multiple hydrographs from a file, running HEC-RAS simulations
    for each and extracting results.

    Parameters
    ----------
    project_path : str or Path
        Path to HEC-RAS project directory.
    hydrograph_file : str or Path
        Path to file containing hydrographs (one per column).
    save_dir : str or Path
        Base directory to save extracted data for each simulation.
    prefix : str, optional, default="M40"
        Prefix for output file names.
    start_col : int, optional, default=0
        Starting column index (0-based) to process.
    end_col : int, optional
        Ending column index (exclusive). If None, processes all columns.
    project_file : str, optional, default="Flood_GNN.prj"
        Name of HEC-RAS project file.
    u01_file : str, optional, default="Flood_GNN.u01"
        Name of HEC-RAS U01 file to modify.
    timeout : float, optional
        Maximum time per simulation in seconds.
    save_computation_times : bool, optional, default=True
        Whether to save computation times to a file.

    Raises
    ------
    FileNotFoundError
        If required files are not found.
    ValueError
        If column indices are invalid.
    """
    project_path = Path(project_path)
    u01_file_path = project_path / u01_file

    if not u01_file_path.exists():
        raise FileNotFoundError(f"U01 file not found: {u01_file_path}")

    hydrograph_file = Path(hydrograph_file)
    if not hydrograph_file.exists():
        raise FileNotFoundError(f"Hydrograph file not found: {hydrograph_file}")

    # Read hydrographs
    hydrographs_df = read_hydrographs(hydrograph_file)

    num_cols = hydrographs_df.shape[1]
    if start_col < 0 or start_col >= num_cols:
        raise ValueError(
            f"start_col {start_col} is out of range [0, {num_cols})"
        )

    if end_col is None:
        end_col = num_cols
    elif end_col < 0 or end_col > num_cols:
        raise ValueError(f"end_col {end_col} is out of range [0, {num_cols}]")

    if start_col >= end_col:
        raise ValueError(f"start_col {start_col} must be < end_col {end_col}")

    save_dir = Path(save_dir)
    computation_times = []

    for col_idx in range(start_col, end_col):
        identifier = f"T{col_idx + 1}"
        col_name = hydrographs_df.columns[col_idx]
        hydrograph_values = hydrographs_df[col_name].values

        # Format hydrograph values
        formatted_values = format_hydrograph_values(hydrograph_values)

        # Split into lines of 10 values each (80 characters)
        lines = []
        for i in range(0, len(formatted_values), 10):
            line = "".join(formatted_values[i : i + 10])
            lines.append(line + "\n")

        # Modify U01 file
        modify_u01_file(u01_file_path, lines)

        # Run simulation
        try:
            comp_time, success = run_hec_ras_simulation(
                project_path, project_file=project_file, timeout=timeout
            )
            computation_times.append((identifier, comp_time, success))

            if success:
                # Extract data from HDF5
                hdf5_file = project_path / f"{project_file[:-4]}.hdf"
                if hdf5_file.exists():
                    sim_save_dir = save_dir / identifier
                    extract_and_save_data(
                        hdf5_file,
                        identifier,
                        sim_save_dir,
                        prefix=prefix,
                    )
                    print(f"Completed simulation {identifier}")
                else:
                    print(f"Warning: HDF5 file not found for {identifier}")
            else:
                print(f"Warning: Simulation {identifier} did not complete successfully")

        except Exception as e:
            print(f"Error running simulation {identifier}: {e}")
            computation_times.append((identifier, 0.0, False))

    # Save computation times
    if save_computation_times and computation_times:
        times_df = pd.DataFrame(
            computation_times, columns=["Identifier", "Time (s)", "Success"]
        )
        times_file = save_dir / "computation_times.txt"
        times_df.to_csv(times_file, sep="\t", index=False)
        print(f"Computation times saved to {times_file}")

