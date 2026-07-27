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
Synthetic hydrograph generation utilities.

This module provides functions for generating synthetic hydrographs from
base hydrograph templates using random scaling factors.
"""

import os
import re
import tempfile
from pathlib import Path
from typing import Optional, Tuple, Union

import numpy as np
import pandas as pd


def generate_synthetic_hydrographs(
    base_hydrographs: Union[pd.DataFrame, str, Path],
    num_synthetic: int,
    scale_range: Tuple[float, float] = (0.8, 1.2),
    random_seed: Optional[int] = None,
) -> pd.DataFrame:
    r"""
    Generate synthetic hydrographs from base hydrograph templates.

    This function creates synthetic hydrographs by randomly selecting base
    hydrographs and scaling them by random factors within a specified range.

    Parameters
    ----------
    base_hydrographs : pd.DataFrame or str or Path
        Base hydrograph data. Can be a DataFrame or path to a file containing
        base hydrographs. Each column represents a base hydrograph time series.
    num_synthetic : int
        Number of synthetic hydrographs to generate.
    scale_range : Tuple[float, float], optional, default=(0.8, 1.2)
        Tuple of (min_scale, max_scale) for random scaling factors.
    random_seed : int, optional
        Random seed for reproducibility. If None, uses current random state.

    Returns
    -------
    pd.DataFrame
        DataFrame containing synthetic hydrographs. Each column represents
        a synthetic hydrograph time series with column names 'T1', 'T2', etc.

    Raises
    ------
    ValueError
        If ``num_synthetic`` is not positive or if ``scale_range`` is invalid.
    FileNotFoundError
        If ``base_hydrographs`` is a path and the file does not exist.

    Examples
    --------
    >>> import pandas as pd
    >>> base_df = pd.read_csv("base_hydrographs.txt", delimiter='\t')
    >>> synthetic = generate_synthetic_hydrographs(base_df, num_synthetic=10)
    >>> synthetic.shape
    (n_timesteps, 10)
    """
    if isinstance(num_synthetic, bool) or not isinstance(num_synthetic, int):
        raise TypeError(
            f"num_synthetic must be an integer, got {type(num_synthetic).__name__}"
        )
    if num_synthetic <= 0:
        raise ValueError(f"num_synthetic must be positive, got {num_synthetic}")

    if not isinstance(scale_range, (tuple, list)) or len(scale_range) != 2:
        raise ValueError(
            f"scale_range must contain exactly two values, got {scale_range}"
        )
    try:
        min_scale, max_scale = (float(value) for value in scale_range)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"scale_range must contain numeric values, got {scale_range}"
        ) from exc
    if (
        not np.isfinite(min_scale)
        or not np.isfinite(max_scale)
        or min_scale <= 0
        or min_scale >= max_scale
    ):
        raise ValueError(
            f"scale_range must be (min, max) with 0 < min < max, got {scale_range}"
        )

    if random_seed is not None and (
        isinstance(random_seed, bool) or not isinstance(random_seed, int)
    ):
        raise TypeError(
            f"random_seed must be an integer or None, got {type(random_seed).__name__}"
        )
    rng = np.random.default_rng(random_seed)

    # Load base hydrographs if path provided
    if isinstance(base_hydrographs, (str, Path)):
        base_hydrographs = pd.read_csv(base_hydrographs, delimiter="\t")

    if not isinstance(base_hydrographs, pd.DataFrame):
        raise TypeError(
            "base_hydrographs must be DataFrame, str, or Path, got "
            f"{type(base_hydrographs)}"
        )

    if base_hydrographs.shape[0] == 0:
        raise ValueError("base_hydrographs must contain at least one timestep")

    try:
        numeric_hydrographs = base_hydrographs.apply(pd.to_numeric, errors="raise")
    except (TypeError, ValueError) as exc:
        raise ValueError("base_hydrographs must contain only numeric values") from exc
    base_values = numeric_hydrographs.to_numpy(dtype=np.float64, copy=False)
    if not np.isfinite(base_values).all():
        raise ValueError("base_hydrographs must contain only finite values")

    num_base = numeric_hydrographs.shape[1]
    if num_base == 0:
        raise ValueError("base_hydrographs must contain at least one column")

    selected_columns = rng.integers(0, num_base, size=num_synthetic)
    scale_factors = rng.uniform(min_scale, max_scale, size=num_synthetic)
    with np.errstate(over="ignore", invalid="ignore"):
        synthetic_values = base_values[:, selected_columns] * scale_factors
    if not np.isfinite(synthetic_values).all():
        raise ValueError(
            "Scaling generated non-finite hydrograph values; reduce scale_range "
            "or the magnitude of the base data"
        )
    headers = [f"T{i}" for i in range(1, 1 + num_synthetic)]
    return pd.DataFrame(synthetic_values, columns=headers)


def save_hydrographs(
    hydrographs: pd.DataFrame,
    output_path: Union[str, Path],
    delimiter: str = "\t",
) -> None:
    r"""
    Save hydrographs to a text file.

    Parameters
    ----------
    hydrographs : pd.DataFrame
        DataFrame containing hydrographs to save. Each column represents
        a hydrograph time series.
    output_path : str or Path
        Path to output file.
    delimiter : str, optional, default='\t'
        Delimiter to use in output file.

    Raises
    ------
    TypeError
        If ``hydrographs`` is not a DataFrame.
    ValueError
        If values are empty, non-numeric, non-finite, or identifiers are
        unsafe for FloodForecaster file names.
    OSError
        If the file cannot be written.
    """
    if not isinstance(hydrographs, pd.DataFrame):
        raise TypeError("hydrographs must be a pandas DataFrame")
    if hydrographs.empty or hydrographs.shape[1] == 0:
        raise ValueError("hydrographs must contain at least one row and one column")
    if (
        not isinstance(delimiter, str)
        or not delimiter
        or "\n" in delimiter
        or "\r" in delimiter
    ):
        raise ValueError("delimiter must be a non-empty string without newlines")

    column_names = [str(column) for column in hydrographs.columns]
    if len(set(column_names)) != len(column_names) or any(
        re.fullmatch(r"[A-Za-z0-9_.-]+", name) is None for name in column_names
    ):
        raise ValueError(
            "hydrograph column names must be unique and contain only letters, "
            "numbers, periods, underscores, or hyphens"
        )
    try:
        numeric_hydrographs = hydrographs.apply(pd.to_numeric, errors="raise")
    except (TypeError, ValueError) as exc:
        raise ValueError("hydrographs must contain only numeric values") from exc
    if not np.isfinite(numeric_hydrographs.to_numpy(dtype=np.float64)).all():
        raise ValueError("hydrographs must contain only finite values")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_fd, temp_name = tempfile.mkstemp(
        prefix=f".{output_path.name}.",
        suffix=".tmp",
        dir=output_path.parent,
        text=True,
    )
    os.close(temp_fd)
    try:
        numeric_hydrographs.to_csv(
            temp_name,
            sep=delimiter,
            index=False,
            header=True,
            encoding="utf-8",
            lineterminator="\n",
        )
        os.replace(temp_name, output_path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)

