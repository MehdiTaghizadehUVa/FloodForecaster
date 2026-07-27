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

import math
import os
import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import List, Optional, Tuple, Union

import h5py
import numpy as np
import pandas as pd

try:
    from win32com import client as win32_client

    HAS_WIN32COM = True
except ImportError:
    win32_client = None
    HAS_WIN32COM = False


NATIVE_HDF5_FORMAT = "FloodForecaster"
NATIVE_HDF5_FORMAT_VERSION = 1
NATIVE_HDF5_FILE_NAME = "flood_forecaster.h5"
NATIVE_DYNAMIC_KEYS = ("WD", "VX", "VY")
NATIVE_BOUNDARY_KEYS = ("inflow",)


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
    if df.empty or df.shape[1] == 0:
        raise ValueError(f"Hydrograph file contains no data: {file_path}")

    df.columns = [str(column).strip().lstrip("\ufeff") for column in df.columns]
    if any(not column for column in df.columns):
        raise ValueError(f"Hydrograph file contains an empty column name: {file_path}")
    if len(set(df.columns)) != len(df.columns):
        raise ValueError(
            f"Hydrograph file contains duplicate column names: {file_path}"
        )

    try:
        values = df.to_numpy(dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"Hydrograph file must contain only numeric values: {file_path}"
        ) from exc
    if not np.isfinite(values).all():
        raise ValueError(
            f"Hydrograph file contains NaN or infinite values: {file_path}"
        )
    return df


def resolve_plan_hdf_path(
    project_path: Union[str, Path],
    project_file: str = "Flood_GNN.prj",
    require_exists: bool = True,
) -> Path:
    r"""Resolve the current plan's HDF output from a HEC-RAS project file.

    Set ``require_exists=False`` when resolving the output path before the
    first computation creates it.
    """
    project_path = Path(project_path)
    project_file_path = project_path / project_file
    if not project_file_path.exists():
        raise FileNotFoundError(f"Project file not found: {project_file_path}")

    project_contents = project_file_path.read_text(encoding="utf-8", errors="replace")
    match = re.search(
        r"^\s*Current Plan\s*=\s*(?P<plan>p\d{2})\s*$",
        project_contents,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    if match is None:
        raise ValueError(
            "Project file does not declare a valid 'Current Plan=pNN': "
            f"{project_file_path}"
        )

    plan_name = match.group("plan").lower()
    hdf_path = project_path / f"{project_file_path.stem}.{plan_name}.hdf"
    if require_exists and not hdf_path.exists():
        raise FileNotFoundError(
            f"Current-plan HDF output not found: {hdf_path}. "
            "Run the current HEC-RAS plan before extracting results."
        )
    return hdf_path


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
        try:
            numeric_value = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"Hydrograph value must be numeric, got {value!r}"
            ) from exc
        if not math.isfinite(numeric_value):
            raise ValueError(f"Hydrograph values must be finite, got {numeric_value}")

        for precision in range(6, 0, -1):
            str_value = f"{numeric_value:.{precision}g}"
            if "e" in str_value:
                mantissa, exponent = str_value.split("e", maxsplit=1)
                str_value = f"{mantissa}e{int(exponent)}"
            if len(str_value) <= 8:
                formatted_values.append(f"{str_value:>8}")
                break
        else:
            raise ValueError(
                f"Hydrograph value {numeric_value} cannot be represented in an "
                "8-character field"
            )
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

    with open(u01_file_path, "r", encoding="utf-8", newline="") as file:
        lines = file.readlines()

    hydrograph_marker_idx = None
    marker_match = None
    for i, line in enumerate(lines):
        match = re.match(
            r"^(?P<prefix>\s*Flow Hydrograph=\s*)(?P<count>\d+)"
            r"(?P<suffix>[^\r\n]*)(?P<newline>\r?\n)?$",
            line,
        )
        if match:
            hydrograph_marker_idx = i
            marker_match = match
            break

    if hydrograph_marker_idx is None or marker_match is None:
        raise ValueError(
            f"'Flow Hydrograph=' line not found in U01 file: {u01_file_path}"
        )

    newline = marker_match.group("newline") or "\n"
    normalized_lines = []
    new_value_count = 0
    for line_number, line in enumerate(new_hydrograph_data, start=1):
        content = str(line).rstrip("\r\n")
        if not content or len(content) > 80 or len(content) % 8 != 0:
            raise ValueError(
                "Each hydrograph line must contain 1-10 fixed-width "
                "8-character values; "
                f"line {line_number} has {len(content)} characters"
            )
        for offset in range(0, len(content), 8):
            field = content[offset : offset + 8]
            try:
                value = float(field)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid hydrograph field {field!r} on line {line_number}"
                ) from exc
            if not math.isfinite(value):
                raise ValueError(
                    "Hydrograph fields must be finite; got "
                    f"{field!r} on line {line_number}"
                )
            new_value_count += 1
        normalized_lines.append(content + newline)

    if new_value_count == 0:
        raise ValueError("new_hydrograph_data must contain at least one value")

    old_value_count = int(marker_match.group("count"))
    old_line_count = math.ceil(old_value_count / 10)
    hydrograph_start_idx = hydrograph_marker_idx + 1
    hydrograph_end_idx = hydrograph_start_idx + old_line_count
    if hydrograph_end_idx > len(lines):
        raise ValueError(
            f"U01 file declares {old_value_count} hydrograph values but is truncated: "
            f"{u01_file_path}"
        )

    lines[hydrograph_marker_idx] = (
        f"{marker_match.group('prefix')}{new_value_count}"
        f"{marker_match.group('suffix')}{newline}"
    )
    lines[hydrograph_start_idx:hydrograph_end_idx] = normalized_lines

    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f".{u01_file_path.name}.",
        suffix=".tmp",
        dir=u01_file_path.parent,
        text=True,
    )
    try:
        with os.fdopen(temp_fd, "w", encoding="utf-8", newline="") as file:
            file.writelines(lines)
        os.replace(temp_name, u01_file_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def run_hec_ras_simulation(
    project_path: Union[str, Path],
    project_file: str = "Flood_GNN.prj",
    timeout: Optional[float] = None,
    check_interval: float = 5.0,
    controller_progid: str = "RAS65.HECRASController",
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
    controller_progid : str, optional, default="RAS65.HECRASController"
        Windows COM program identifier for the installed HEC-RAS version.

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
    if not HAS_WIN32COM or win32_client is None:
        raise ImportError(
            "win32com is required for HEC-RAS automation. "
            "This functionality is only available on Windows."
        )

    if check_interval <= 0:
        raise ValueError("check_interval must be greater than zero")
    if timeout is not None and timeout <= 0:
        raise ValueError("timeout must be greater than zero when provided")

    project_path = Path(project_path)
    project_file_path = project_path / project_file

    if not project_file_path.exists():
        raise FileNotFoundError(f"Project file not found: {project_file_path}")

    hec_ras = None
    project_opened = False
    try:
        hec_ras = win32_client.Dispatch(controller_progid)
        hec_ras.Project_Open(str(project_file_path))
        project_opened = True

        start_time = time.monotonic()
        hec_ras.Compute_CurrentPlan(None, None, False)
        while hec_ras.Compute_Complete() != 1:
            elapsed_time = time.monotonic() - start_time
            if timeout is not None and elapsed_time >= timeout:
                cancel_compute = getattr(hec_ras, "Compute_Cancel", None)
                if callable(cancel_compute):
                    cancel_compute()
                raise RuntimeError(
                    f"HEC-RAS computation timed out after {timeout:.1f} seconds"
                )
            time.sleep(check_interval)

        return time.monotonic() - start_time, True
    finally:
        if hec_ras is not None:
            if project_opened:
                try:
                    hec_ras.Project_Close()
                except Exception:
                    pass
            try:
                hec_ras.QuitRAS()
            except Exception:
                pass


def _normalize_geometry(xy_data: np.ndarray) -> np.ndarray:
    min_xy = xy_data.min(axis=0)
    coordinate_range = xy_data.max(axis=0) - min_xy
    coordinate_range[coordinate_range == 0.0] = 1.0
    return ((xy_data - min_xy) / coordinate_range).astype(np.float32)


def _as_feature_matrix(array: np.ndarray, label: str) -> np.ndarray:
    values = np.asarray(array, dtype=np.float32)
    if values.ndim == 1:
        values = values[:, None]
    if values.ndim != 2:
        raise ValueError(f"Static feature {label} must have shape (N,) or (N, C)")
    return values


def _write_native_flood_hdf5(
    output_path: Path,
    identifier: str,
    split_name: str,
    prefix: str,
    xy_data: np.ndarray,
    ce_data: np.ndarray,
    ca_data: np.ndarray,
    terrain_data: dict,
    dynamic_data: dict,
    inflow_data: np.ndarray,
) -> None:
    static_entries = [
        (f"{prefix}_XY.txt", xy_data),
        (f"{prefix}_CA.txt", ca_data),
        (f"{prefix}_CE.txt", ce_data),
        (f"{prefix}_CS.txt", terrain_data["CS"]),
        (f"{prefix}_FA.txt", terrain_data["FA"]),
        (f"{prefix}_A.txt", terrain_data["A"]),
        (f"{prefix}_CU.txt", terrain_data["CU"]),
    ]
    static_names = [name for name, _ in static_entries]
    static_tensor = np.concatenate(
        [_as_feature_matrix(values, name) for name, values in static_entries],
        axis=1,
    ).astype(np.float32, copy=False)
    geometry = _normalize_geometry(xy_data)
    cell_area = _as_feature_matrix(ca_data, f"{prefix}_CA.txt")
    if cell_area.shape[1] != 1:
        raise ValueError("Cell area must contain exactly one feature column")
    cell_area = cell_area[:, 0]
    dynamic = np.stack(
        [dynamic_data[key] for key in NATIVE_DYNAMIC_KEYS], axis=-1
    ).astype(np.float32, copy=False)
    boundary = np.asarray(inflow_data, dtype=np.float32)
    if boundary.shape[1] == 2:
        boundary = boundary[:, 1:2]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with h5py.File(output_path, "a") as dataset:
        if "format" not in dataset.attrs:
            dataset.attrs["format"] = NATIVE_HDF5_FORMAT
            dataset.attrs["format_version"] = NATIVE_HDF5_FORMAT_VERSION
            dataset.attrs["geometry_transform"] = "unit_box"
            dataset.attrs["dynamic_keys"] = np.asarray(
                NATIVE_DYNAMIC_KEYS, dtype=h5py.string_dtype("utf-8")
            )
            dataset.attrs["boundary_keys"] = np.asarray(
                NATIVE_BOUNDARY_KEYS, dtype=h5py.string_dtype("utf-8")
            )
            dataset.attrs["static_feature_names"] = np.asarray(
                static_names, dtype=h5py.string_dtype("utf-8")
            )
            dataset.create_dataset("geometry", data=geometry, dtype=np.float32)
            dataset.create_dataset("static", data=static_tensor, dtype=np.float32)
            dataset.create_dataset("cell_area", data=cell_area, dtype=np.float32)
            dataset.create_group("runs")
            dataset.create_group("splits")
        else:
            if dataset.attrs.get("format") != NATIVE_HDF5_FORMAT:
                raise ValueError(
                    f"Output file is not a {NATIVE_HDF5_FORMAT} dataset: {output_path}"
                )
            format_version = int(dataset.attrs.get("format_version", -1))
            if format_version != NATIVE_HDF5_FORMAT_VERSION:
                raise ValueError(
                    f"Unsupported FloodForecaster HDF5 version in {output_path}"
                )
            shared_arrays = {
                "geometry": geometry,
                "static": static_tensor,
                "cell_area": cell_area,
            }
            for name, expected in shared_arrays.items():
                matches_existing = name in dataset and np.array_equal(
                    dataset[name][...], expected
                )
                if not matches_existing:
                    raise ValueError(
                        f"Shared dataset {name!r} does not match existing file "
                        f"{output_path}"
                    )

        runs = dataset["runs"]
        pending_name = f"__pending__{uuid.uuid4().hex}"
        pending = runs.create_group(pending_name)
        try:
            pending.attrs["sequence_length"] = int(dynamic.shape[0])
            pending.create_dataset("dynamic", data=dynamic, dtype=np.float32)
            pending.create_dataset("boundary", data=boundary, dtype=np.float32)
            dataset.flush()
            if identifier in runs:
                del runs[identifier]
            runs.move(pending_name, identifier)
        except Exception:
            if pending_name in runs:
                del runs[pending_name]
            raise

        splits = dataset["splits"]
        string_dtype = h5py.string_dtype("utf-8")
        if split_name not in splits:
            split_dataset = splits.create_dataset(
                split_name,
                shape=(0,),
                maxshape=(None,),
                dtype=string_dtype,
            )
        else:
            split_dataset = splits[split_name]
        existing_ids = split_dataset.asstr()[...].tolist()
        if identifier not in existing_ids:
            split_dataset.resize((len(existing_ids) + 1,))
            split_dataset[-1] = identifier
        dataset.flush()


def extract_and_save_data(
    hdf5_file: Union[str, Path],
    identifier: str,
    save_dir: Union[str, Path],
    prefix: str = "M40",
    save_geometry: bool = True,
    float_format: str = "%.9f",
    static_feature_dir: Optional[Union[str, Path]] = None,
    flow_area_name: Optional[str] = None,
    inflow_boundary_name: Optional[str] = None,
    list_file_name: str = "train.txt",
    output_format: str = "text",
    dataset_file_name: str = NATIVE_HDF5_FILE_NAME,
    split_name: Optional[str] = None,
) -> None:
    r"""
    Extract data from a HEC-RAS HDF5 output file.

    Extracts geometry, time series, and boundary condition data from HEC-RAS
    HDF5 output files and saves either native FloodForecaster HDF5 or legacy text.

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
    output_format : {"text", "hdf5"}, optional, default="text"
        Output storage format. Native HDF5 avoids intermediate text files.
    dataset_file_name : str, optional, default="flood_forecaster.h5"
        Native HDF5 file name inside ``save_dir``.
    split_name : str, optional
        Native HDF5 split receiving ``identifier``. Defaults to the stem of
        ``list_file_name``.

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

    if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(identifier)):
        raise ValueError(
            "identifier may contain only letters, numbers, periods, underscores, "
            "and hyphens"
        )
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix):
        raise ValueError("prefix contains unsupported filename characters")
    normalized_output_format = str(output_format).lower()
    if normalized_output_format not in {"text", "hdf5"}:
        raise ValueError("output_format must be either 'text' or 'hdf5'")
    resolved_split_name = split_name or Path(list_file_name).stem
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", resolved_split_name):
        raise ValueError("split_name contains unsupported HDF5 path characters")
    if Path(dataset_file_name).name != dataset_file_name:
        raise ValueError("dataset_file_name must be a file name without directories")

    save_dir = Path(save_dir)
    save_dir.mkdir(parents=True, exist_ok=True)

    def require_dataset(hdf: h5py.File, path: str) -> h5py.Dataset:
        if path not in hdf or not isinstance(hdf[path], h5py.Dataset):
            raise KeyError(f"Required HEC-RAS dataset not found: {path}")
        return hdf[path]

    def finite_array(dataset: h5py.Dataset, label: str) -> np.ndarray:
        array = np.asarray(dataset, dtype=np.float64)
        if not np.isfinite(array).all():
            raise ValueError(f"HEC-RAS dataset {label} contains NaN or infinite values")
        return array

    def save_array(path: Path, array: np.ndarray) -> None:
        temp_fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        os.close(temp_fd)
        try:
            np.savetxt(temp_name, array, fmt=float_format, delimiter="\t")
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    with h5py.File(hdf5_file, "r") as hdf:
        geometry_areas_path = "Geometry/2D Flow Areas"
        if geometry_areas_path not in hdf:
            raise KeyError(f"Required HEC-RAS group not found: {geometry_areas_path}")
        geometry_areas = hdf[geometry_areas_path]
        area_candidates = [
            name
            for name, value in geometry_areas.items()
            if isinstance(value, h5py.Group)
            and "Cells Minimum Elevation" in value
            and "Cells Surface Area" in value
        ]
        if flow_area_name is None:
            if len(area_candidates) != 1:
                raise ValueError(
                    "Unable to select a unique HEC-RAS 2D flow area; "
                    f"found {area_candidates}. Pass flow_area_name explicitly."
                )
            flow_area_name = area_candidates[0]
        elif flow_area_name not in area_candidates:
            raise KeyError(
                f"HEC-RAS flow area {flow_area_name!r} was not found; "
                f"available areas are {area_candidates}"
            )

        xy_path = f"{geometry_areas_path}/Cell Points"
        if xy_path not in hdf:
            xy_path = f"{geometry_areas_path}/{flow_area_name}/Cells Center Coordinate"
        xy_data = finite_array(require_dataset(hdf, xy_path), xy_path)
        if xy_data.ndim != 2 or xy_data.shape[1] != 2 or xy_data.shape[0] == 0:
            raise ValueError(f"Geometry dataset {xy_path} must have shape (N, 2)")
        reference_cell_count = xy_data.shape[0]

        geometry_root = f"{geometry_areas_path}/{flow_area_name}"
        ce_path = f"{geometry_root}/Cells Minimum Elevation"
        ca_path = f"{geometry_root}/Cells Surface Area"
        ce_data = np.asarray(require_dataset(hdf, ce_path), dtype=np.float64)
        ca_data = np.asarray(require_dataset(hdf, ca_path), dtype=np.float64)

        results_root = (
            "Results/Unsteady/Output/Output Blocks/Base Output/"
            f"Unsteady Time Series/2D Flow Areas/{flow_area_name}"
        )
        dynamic_paths = {
            "WD": f"{results_root}/Cell Invert Depth",
            "VX": f"{results_root}/Cell Velocity - Velocity X",
            "VY": f"{results_root}/Cell Velocity - Velocity Y",
        }
        dynamic_data = {
            key: np.asarray(require_dataset(hdf, path), dtype=np.float64)
            for key, path in dynamic_paths.items()
        }

        boundary_root = f"{results_root}/Boundary Conditions"
        if boundary_root not in hdf or not isinstance(hdf[boundary_root], h5py.Group):
            raise KeyError(f"Required HEC-RAS group not found: {boundary_root}")
        boundary_group = hdf[boundary_root]
        aggregate_boundaries = [
            name
            for name, value in boundary_group.items()
            if isinstance(value, h5py.Dataset) and "per face" not in name.lower()
        ]
        if inflow_boundary_name is None:
            inflow_candidates = [
                name
                for name in aggregate_boundaries
                if any(token in name.lower() for token in ("inflow", "upstream", "ups"))
            ]
            if len(inflow_candidates) != 1:
                raise ValueError(
                    "Unable to select a unique inflow boundary; "
                    f"found {aggregate_boundaries}. Pass inflow_boundary_name "
                    "explicitly."
                )
            inflow_boundary_name = inflow_candidates[0]
        inflow_path = f"{boundary_root}/{inflow_boundary_name}"
        inflow_data = finite_array(require_dataset(hdf, inflow_path), inflow_path)

    for label, array in {"CE": ce_data, "CA": ca_data}.items():
        if array.ndim not in (1, 2) or array.shape[0] < reference_cell_count:
            raise ValueError(
                f"{label} must contain at least {reference_cell_count} cell rows; "
                f"got {array.shape}"
            )
    ce_data = ce_data[:reference_cell_count]
    ca_data = ca_data[:reference_cell_count]
    for label, array in {"CE": ce_data, "CA": ca_data}.items():
        if not np.isfinite(array).all():
            raise ValueError(
                f"{label} contains NaN or infinite values in the reference cells"
            )

    sequence_lengths = set()
    for label, array in dynamic_data.items():
        if array.ndim != 2 or array.shape[1] < reference_cell_count:
            raise ValueError(
                f"{label} must have shape (T, N) with N >= {reference_cell_count}; "
                f"got {array.shape}"
            )
        sequence_lengths.add(array.shape[0])
        dynamic_data[label] = array[:, :reference_cell_count]
        if not np.isfinite(dynamic_data[label]).all():
            raise ValueError(
                f"{label} contains NaN or infinite values in the reference cells"
            )
    if inflow_data.ndim == 1:
        inflow_data = inflow_data[:, None]
    if inflow_data.ndim != 2 or inflow_data.shape[1] not in (1, 2):
        raise ValueError(
            "Inflow boundary must have one value column or [time, value]; "
            f"got {inflow_data.shape}"
        )
    sequence_lengths.add(inflow_data.shape[0])
    if len(sequence_lengths) != 1:
        raise ValueError(
            "Dynamic and boundary datasets have inconsistent sequence lengths: "
            f"{sequence_lengths}"
        )

    terrain_data = {}
    if static_feature_dir is not None:
        static_feature_dir = Path(static_feature_dir)
        for key in ("A", "CS", "FA", "CU"):
            source = static_feature_dir / f"{prefix}_{key}.txt"
            if not source.exists():
                raise FileNotFoundError(f"Required terrain feature not found: {source}")
            values = np.loadtxt(source, dtype=np.float64, ndmin=2)
            if values.shape[0] != reference_cell_count:
                raise ValueError(
                    f"Terrain feature {source} must contain "
                    f"{reference_cell_count} rows; got {values.shape}"
                )
            if not np.isfinite(values).all():
                raise ValueError(
                    f"Terrain feature {source} contains NaN or infinite values"
                )
            terrain_data[key] = values

    if normalized_output_format == "hdf5":
        if len(terrain_data) != 4:
            raise ValueError(
                "static_feature_dir is required when writing native HDF5 data"
            )
        _write_native_flood_hdf5(
            save_dir / dataset_file_name,
            str(identifier),
            resolved_split_name,
            prefix,
            xy_data,
            ce_data,
            ca_data,
            terrain_data,
            dynamic_data,
            inflow_data,
        )
        return

    if save_geometry:
        save_array(save_dir / f"{prefix}_XY.txt", xy_data)
        save_array(save_dir / f"{prefix}_CE.txt", ce_data)
        save_array(save_dir / f"{prefix}_CA.txt", ca_data)
        for key, values in terrain_data.items():
            save_array(save_dir / f"{prefix}_{key}.txt", values)

    for key, array in dynamic_data.items():
        save_array(save_dir / f"{prefix}_{key}_{identifier}.txt", array)
    save_array(save_dir / f"{prefix}_US_InF_{identifier}.txt", inflow_data)

    list_path = save_dir / list_file_name
    existing_ids = []
    if list_path.exists():
        existing_ids = [
            line.strip().lstrip("\ufeff")
            for line in list_path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
    if identifier not in existing_ids:
        existing_ids.append(identifier)
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f".{list_path.name}.", suffix=".tmp", dir=list_path.parent, text=True
    )
    try:
        with os.fdopen(temp_fd, "w", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(existing_ids) + "\n")
        os.replace(temp_name, list_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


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
    static_feature_dir: Optional[Union[str, Path]] = None,
    flow_area_name: Optional[str] = None,
    inflow_boundary_name: Optional[str] = None,
    controller_progid: str = "RAS65.HECRASController",
    raise_on_failure: bool = True,
    restore_u01: bool = True,
    output_format: str = "hdf5",
    dataset_file_name: str = NATIVE_HDF5_FILE_NAME,
    split_name: str = "train",
) -> pd.DataFrame:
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
    static_feature_dir : str or Path, optional
        Directory containing ``<prefix>_A/CS/FA/CU.txt`` terrain features.
    flow_area_name : str, optional
        Explicit 2D flow-area name. Required when discovery is ambiguous.
    inflow_boundary_name : str, optional
        Explicit aggregate inflow dataset name. Required when discovery is
        ambiguous.
    controller_progid : str, optional
        Windows COM program identifier for the installed HEC-RAS version.
    raise_on_failure : bool, optional, default=True
        Raise a summary error after all selected simulations have run if any
        failed.
    restore_u01 : bool, optional, default=True
        Restore the original U01 bytes after the batch, including failures.
    output_format : {"hdf5", "text"}, optional, default="hdf5"
        Dataset storage format. HDF5 is the direct, recommended path.
    dataset_file_name : str, optional, default="flood_forecaster.h5"
        Native HDF5 file name inside ``save_dir``.
    split_name : str, optional, default="train"
        Native HDF5 split receiving generated run identifiers.

    Returns
    -------
    pd.DataFrame
        One row per attempted run with identifier, elapsed time, success, and
        error details.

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
    save_dir.mkdir(parents=True, exist_ok=True)
    identifiers = [str(name) for name in hydrographs_df.columns[start_col:end_col]]
    invalid_identifiers = [
        identifier
        for identifier in identifiers
        if re.fullmatch(r"[A-Za-z0-9_.-]+", identifier) is None
    ]
    if invalid_identifiers:
        raise ValueError(
            "Hydrograph run identifiers may contain only letters, numbers, "
            f"periods, underscores, and hyphens; got {invalid_identifiers}"
        )
    if re.fullmatch(r"[A-Za-z0-9_.-]+", prefix) is None:
        raise ValueError("prefix contains unsupported filename characters")
    normalized_output_format = str(output_format).lower()
    if normalized_output_format not in {"hdf5", "text"}:
        raise ValueError("output_format must be either 'hdf5' or 'text'")

    required_static = [
        save_dir / f"{prefix}_{key}.txt"
        for key in ("XY", "CE", "CA", "A", "CS", "FA", "CU")
    ]
    static_output_exists = all(path.exists() for path in required_static)
    if normalized_output_format == "hdf5" or not static_output_exists:
        if static_feature_dir is None:
            inferred_static_dir = project_path.parent / "Terrain_Features"
            if inferred_static_dir.is_dir():
                static_feature_dir = inferred_static_dir
            else:
                raise FileNotFoundError(
                    "FloodForecaster terrain feature directory was not provided and "
                    f"could not be inferred at {inferred_static_dir}"
                )
        static_feature_dir = Path(static_feature_dir)
        missing_features = [
            static_feature_dir / f"{prefix}_{key}.txt"
            for key in ("A", "CS", "FA", "CU")
            if not (static_feature_dir / f"{prefix}_{key}.txt").exists()
        ]
        if missing_features:
            raise FileNotFoundError(
                f"Required terrain feature files not found: {missing_features}"
            )

    hdf5_file = resolve_plan_hdf_path(
        project_path, project_file, require_exists=False
    )
    original_u01 = u01_file_path.read_bytes()
    results = []

    try:
        for col_idx in range(start_col, end_col):
            identifier = str(hydrographs_df.columns[col_idx])
            computation_time = 0.0
            try:
                formatted_values = format_hydrograph_values(
                    hydrographs_df.iloc[:, col_idx].to_numpy()
                )
                lines = [
                    "".join(formatted_values[i : i + 10]) + "\n"
                    for i in range(0, len(formatted_values), 10)
                ]
                modify_u01_file(u01_file_path, lines)

                computation_time, success = run_hec_ras_simulation(
                    project_path,
                    project_file=project_file,
                    timeout=timeout,
                    controller_progid=controller_progid,
                )
                if not success:
                    raise RuntimeError("HEC-RAS reported an unsuccessful computation")

                save_geometry = not all(path.exists() for path in required_static)
                extract_and_save_data(
                    hdf5_file,
                    identifier,
                    save_dir,
                    prefix=prefix,
                    save_geometry=save_geometry,
                    static_feature_dir=static_feature_dir,
                    flow_area_name=flow_area_name,
                    inflow_boundary_name=inflow_boundary_name,
                    output_format=normalized_output_format,
                    dataset_file_name=dataset_file_name,
                    split_name=split_name,
                )
                results.append(
                    {
                        "Identifier": identifier,
                        "Time (s)": computation_time,
                        "Success": True,
                        "Error": "",
                    }
                )
                print(f"Completed simulation {identifier}")
            except Exception as exc:
                results.append(
                    {
                        "Identifier": identifier,
                        "Time (s)": computation_time,
                        "Success": False,
                        "Error": str(exc),
                    }
                )
                print(f"Error running simulation {identifier}: {exc}")
    finally:
        if restore_u01:
            temp_fd, temp_name = tempfile.mkstemp(
                prefix=f".{u01_file_path.name}.",
                suffix=".tmp",
                dir=u01_file_path.parent,
            )
            try:
                with os.fdopen(temp_fd, "wb") as file:
                    file.write(original_u01)
                os.replace(temp_name, u01_file_path)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

    summary = pd.DataFrame(
        results, columns=["Identifier", "Time (s)", "Success", "Error"]
    )
    if save_computation_times:
        times_file = save_dir / "computation_times.txt"
        summary.to_csv(times_file, sep="\t", index=False)
        print(f"Computation times saved to {times_file}")

    failure_count = int((~summary["Success"]).sum()) if not summary.empty else 0
    if failure_count and raise_on_failure:
        report_hint = (
            f" See {save_dir / 'computation_times.txt'}"
            if save_computation_times
            else ""
        )
        raise RuntimeError(
            f"{failure_count} simulation(s) failed.{report_hint}"
        )
    return summary

