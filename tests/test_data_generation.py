# SPDX-FileCopyrightText: Copyright (c) 2023 - 2026 NVIDIA CORPORATION & AFFILIATES.
# SPDX-License-Identifier: Apache-2.0

import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import h5py
import numpy as np
import pandas as pd

from data_generation.hec_ras_automation import (
    extract_and_save_data,
    format_hydrograph_values,
    modify_u01_file,
    resolve_plan_hdf_path,
    run_hec_ras_simulation,
    run_simulation_batch,
)
from data_generation.hydrograph_generation import (
    generate_synthetic_hydrographs,
    save_hydrographs,
)


class HydrographGenerationTests(unittest.TestCase):
    def test_seeded_generation_does_not_modify_numpy_global_rng(self):
        base = pd.DataFrame({"H1": [1.0, 2.0], "H2": [3.0, 4.0]})
        np.random.seed(123)
        expected = np.random.random(2)

        np.random.seed(123)
        first = np.random.random()
        generate_synthetic_hydrographs(base, 2, random_seed=42)
        second = np.random.random()

        np.testing.assert_allclose([first, second], expected)

    def test_generation_rejects_non_finite_input(self):
        base = pd.DataFrame({"H1": [1.0, np.nan]})
        with self.assertRaisesRegex(ValueError, "finite"):
            generate_synthetic_hydrographs(base, 1, random_seed=42)

    def test_generation_rejects_non_finite_scaled_output(self):
        base = pd.DataFrame({"H1": [np.finfo(np.float64).max]})
        with self.assertRaisesRegex(ValueError, "generated non-finite"):
            generate_synthetic_hydrographs(
                base, 1, scale_range=(1.5, 2.0), random_seed=42
            )

    def test_save_rejects_non_finite_values_and_unsafe_identifiers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "hydrographs.txt"
            with self.assertRaisesRegex(ValueError, "finite"):
                save_hydrographs(pd.DataFrame({"H1": [1.0, np.nan]}), output)
            with self.assertRaisesRegex(ValueError, "column names"):
                save_hydrographs(pd.DataFrame({"H 1": [1.0, 2.0]}), output)

    def test_save_and_read_roundtrip_preserves_values_and_identifiers(self):
        expected = pd.DataFrame({"H1": [1.0, 2.0], "H2": [3.0, 4.0]})
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "hydrographs.txt"
            save_hydrographs(expected, output)
            actual = pd.read_csv(output, sep=r"\s+")
        pd.testing.assert_frame_equal(actual, expected)


class U01FormattingTests(unittest.TestCase):
    def test_large_values_remain_valid_eight_character_numbers(self):
        values = [123456789.0, -123456789.0, 1.25e-100]
        rendered = format_hydrograph_values(values)

        self.assertTrue(all(len(value) == 8 for value in rendered))
        for original, value in zip(values, rendered):
            parsed = float(value)
            self.assertTrue(math.isfinite(parsed))
            self.assertLess(abs(parsed - original) / abs(original), 0.05)

    def test_non_finite_values_are_rejected(self):
        for value in (np.nan, np.inf, -np.inf):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "finite"):
                    format_hydrograph_values([value])

    def test_modify_u01_replaces_declared_section_and_updates_count(self):
        original = (
            "Flow Hydrograph= 12\n"
            + "       1" * 10
            + "\n"
            + "       1" * 2
            + "\n"
            + "Stage Hydrograph TW Check=0\n"
        )
        replacement = ["       2" * 10 + "\n"]

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "case.u01"
            path.write_text(original, encoding="utf-8")
            modify_u01_file(path, replacement)
            updated = path.read_text(encoding="utf-8")

        self.assertIn("Flow Hydrograph= 10", updated)
        self.assertEqual(updated.count("       2"), 10)
        self.assertNotIn("       1", updated)
        self.assertTrue(updated.endswith("Stage Hydrograph TW Check=0\n"))

    def test_modify_u01_does_not_overwrite_following_settings(self):
        original = (
            "Flow Hydrograph= 2\n"
            + "       1" * 2
            + "\n"
            + "Stage Hydrograph TW Check=0\n"
        )
        replacement = ["       2" * 10 + "\n", "       2" * 2 + "\n"]

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "case.u01"
            path.write_text(original, encoding="utf-8")
            modify_u01_file(path, replacement)
            updated = path.read_text(encoding="utf-8")

        self.assertIn("Flow Hydrograph= 12", updated)
        self.assertTrue(updated.endswith("Stage Hydrograph TW Check=0\n"))


class HDFExtractionTests(unittest.TestCase):
    @staticmethod
    def _create_plan_hdf(path: Path, *, include_velocity_y: bool = True) -> None:
        with h5py.File(path, "w") as hdf:
            hdf.create_dataset(
                "Geometry/2D Flow Areas/Cell Points",
                data=np.array([[0.0, 0.0], [1.0, 1.0]], dtype=np.float64),
            )
            geometry_root = "Geometry/2D Flow Areas/Flow Area"
            hdf.create_dataset(
                f"{geometry_root}/Cells Minimum Elevation",
                data=np.array([10.0, 11.0, np.nan]),
            )
            hdf.create_dataset(
                f"{geometry_root}/Cells Surface Area",
                data=np.array([2.0, 3.0, 99.0]),
            )
            results_root = (
                "Results/Unsteady/Output/Output Blocks/Base Output/"
                "Unsteady Time Series/2D Flow Areas/Flow Area"
            )
            values = np.arange(9, dtype=np.float32).reshape(3, 3)
            hdf.create_dataset(f"{results_root}/Cell Invert Depth", data=values)
            hdf.create_dataset(
                f"{results_root}/Cell Velocity - Velocity X", data=values + 10
            )
            if include_velocity_y:
                hdf.create_dataset(
                    f"{results_root}/Cell Velocity - Velocity Y", data=values + 20
                )
            hdf.create_dataset(
                f"{results_root}/Boundary Conditions/US Inflow",
                data=np.array([[0.0, 1.0], [1.0, 2.0], [2.0, 3.0]]),
            )

    @staticmethod
    def _create_terrain_features(path: Path) -> None:
        path.mkdir()
        for index, name in enumerate(("A", "CS", "FA", "CU"), start=1):
            np.savetxt(path / f"M40_{name}.txt", np.array([index, index + 1]))

    def test_extraction_writes_flat_run_matrices_and_complete_static_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            hdf_path = root / "Flood_GNN.p01.hdf"
            output_dir = root / "output"
            terrain_dir = root / "terrain"
            self._create_plan_hdf(hdf_path)
            self._create_terrain_features(terrain_dir)

            extract_and_save_data(
                hdf_path,
                "H1",
                output_dir,
                prefix="M40",
                static_feature_dir=terrain_dir,
            )

            expected_files = {
                "M40_XY.txt",
                "M40_CA.txt",
                "M40_CE.txt",
                "M40_A.txt",
                "M40_CS.txt",
                "M40_FA.txt",
                "M40_CU.txt",
                "M40_WD_H1.txt",
                "M40_VX_H1.txt",
                "M40_VY_H1.txt",
                "M40_US_InF_H1.txt",
                "train.txt",
            }
            self.assertEqual(
                {path.name for path in output_dir.iterdir()}, expected_files
            )
            self.assertEqual(
                np.loadtxt(output_dir / "M40_XY.txt", ndmin=2).shape, (2, 2)
            )
            self.assertEqual(
                np.loadtxt(output_dir / "M40_WD_H1.txt", ndmin=2).shape, (3, 2)
            )
            self.assertEqual(
                np.loadtxt(output_dir / "M40_VX_H1.txt", ndmin=2).shape, (3, 2)
            )
            self.assertEqual(
                np.loadtxt(output_dir / "M40_VY_H1.txt", ndmin=2).shape, (3, 2)
            )
            self.assertEqual(
                np.loadtxt(output_dir / "M40_US_InF_H1.txt", ndmin=2).shape,
                (3, 2),
            )
            self.assertEqual(
                (output_dir / "train.txt").read_text().splitlines(), ["H1"]
            )

    def test_extraction_fails_fast_when_a_required_dataset_is_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            hdf_path = root / "Flood_GNN.p01.hdf"
            self._create_plan_hdf(hdf_path, include_velocity_y=False)

            with self.assertRaisesRegex(KeyError, "Velocity Y"):
                extract_and_save_data(hdf_path, "H1", root / "output", prefix="M40")

    def test_native_hdf5_extraction_writes_loader_ready_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            hdf_path = root / "Flood_GNN.p01.hdf"
            output_dir = root / "output"
            terrain_dir = root / "terrain"
            self._create_plan_hdf(hdf_path)
            self._create_terrain_features(terrain_dir)

            for run_id in ("H1", "H2", "H1"):
                extract_and_save_data(
                    hdf_path,
                    run_id,
                    output_dir,
                    static_feature_dir=terrain_dir,
                    output_format="hdf5",
                    split_name="train",
                )

            dataset_path = output_dir / "flood_forecaster.h5"
            self.assertTrue(dataset_path.exists())
            self.assertFalse((output_dir / "M40_WD_H1.txt").exists())
            self.assertFalse((output_dir / "train.txt").exists())
            with h5py.File(dataset_path, "r") as dataset:
                self.assertEqual(dataset.attrs["format"], "FloodForecaster")
                self.assertEqual(dataset.attrs["format_version"], 1)
                np.testing.assert_allclose(
                    dataset["geometry"][...],
                    np.array([[0.0, 0.0], [1.0, 1.0]], dtype=np.float32),
                )
                self.assertEqual(dataset["static"].shape, (2, 8))
                self.assertEqual(dataset["cell_area"].shape, (2,))
                self.assertEqual(dataset["runs/H1/dynamic"].shape, (3, 2, 3))
                self.assertEqual(dataset["runs/H1/boundary"].shape, (3, 1))
                self.assertEqual(dataset["runs/H2/dynamic"].shape, (3, 2, 3))
                np.testing.assert_allclose(
                    dataset["runs/H1/boundary"][..., 0], [1.0, 2.0, 3.0]
                )
                split_ids = dataset["splits/train"].asstr()[...].tolist()
                self.assertEqual(split_ids, ["H1", "H2"])


class BatchSimulationTests(unittest.TestCase):
    @staticmethod
    def _create_project(root: Path) -> str:
        (root / "Flood_GNN.prj").write_text(
            "Proj Title=Flood_GNN\nCurrent Plan=p01\nPlan File=p01\n",
            encoding="utf-8",
        )
        u01_contents = (
            "Flow Hydrograph= 2\n"
            + "       1" * 2
            + "\n"
            + "Stage Hydrograph TW Check=0\n"
        )
        (root / "Flood_GNN.u01").write_text(u01_contents, encoding="utf-8")
        HDFExtractionTests._create_plan_hdf(root / "Flood_GNN.p01.hdf")
        return u01_contents

    def test_plan_hdf_resolution_uses_current_plan(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._create_project(root)
            self.assertEqual(
                resolve_plan_hdf_path(root, "Flood_GNN.prj"),
                root / "Flood_GNN.p01.hdf",
            )

    def test_batch_uses_column_identifier_restores_u01_and_returns_summary(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            original_u01 = self._create_project(root)
            terrain_dir = root / "terrain"
            HDFExtractionTests._create_terrain_features(terrain_dir)
            hydrograph_file = root / "hydrographs.txt"
            hydrograph_file.write_text("H1\n2\n3\n", encoding="utf-8")

            with patch(
                "data_generation.hec_ras_automation.run_hec_ras_simulation",
                return_value=(0.25, True),
            ):
                summary = run_simulation_batch(
                    root,
                    hydrograph_file,
                    root / "output",
                    static_feature_dir=terrain_dir,
                )

            self.assertEqual(summary["Identifier"].tolist(), ["H1"])
            self.assertEqual(summary["Success"].tolist(), [True])
            self.assertTrue((root / "output" / "flood_forecaster.h5").exists())
            self.assertFalse((root / "output" / "M40_WD_H1.txt").exists())
            self.assertTrue((root / "output" / "computation_times.txt").exists())
            self.assertEqual(
                (root / "Flood_GNN.u01").read_text(encoding="utf-8"), original_u01
            )

    def test_batch_allows_simulation_to_create_initial_plan_hdf(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._create_project(root)
            (root / "Flood_GNN.p01.hdf").unlink()
            terrain_dir = root / "terrain"
            HDFExtractionTests._create_terrain_features(terrain_dir)
            hydrograph_file = root / "hydrographs.txt"
            hydrograph_file.write_text("H1\n2\n3\n", encoding="utf-8")

            def create_output(*args, **kwargs):
                HDFExtractionTests._create_plan_hdf(root / "Flood_GNN.p01.hdf")
                return 0.25, True

            with patch(
                "data_generation.hec_ras_automation.run_hec_ras_simulation",
                side_effect=create_output,
            ):
                summary = run_simulation_batch(
                    root,
                    hydrograph_file,
                    root / "output",
                    static_feature_dir=terrain_dir,
                )

            self.assertEqual(summary["Success"].tolist(), [True])

    def test_batch_creates_failure_report_and_raises_after_cleanup(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            original_u01 = self._create_project(root)
            terrain_dir = root / "terrain"
            HDFExtractionTests._create_terrain_features(terrain_dir)
            hydrograph_file = root / "hydrographs.txt"
            hydrograph_file.write_text("H1\n2\n3\n", encoding="utf-8")

            with patch(
                "data_generation.hec_ras_automation.run_hec_ras_simulation",
                side_effect=RuntimeError("simulation failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "1 simulation"):
                    run_simulation_batch(
                        root,
                        hydrograph_file,
                        root / "output",
                        static_feature_dir=terrain_dir,
                    )

            report = pd.read_csv(root / "output" / "computation_times.txt", sep="\t")
            self.assertEqual(report["Success"].tolist(), [False])
            self.assertIn("simulation failed", report["Error"].iloc[0])
            self.assertEqual(
                (root / "Flood_GNN.u01").read_text(encoding="utf-8"), original_u01
            )

    def test_batch_rejects_unsafe_identifier_before_computation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._create_project(root)
            terrain_dir = root / "terrain"
            HDFExtractionTests._create_terrain_features(terrain_dir)
            hydrograph_file = root / "hydrographs.txt"
            hydrograph_file.write_text("H/1\n2\n3\n", encoding="utf-8")

            with patch(
                "data_generation.hec_ras_automation.run_hec_ras_simulation"
            ) as run_simulation:
                with self.assertRaisesRegex(ValueError, "run identifiers"):
                    run_simulation_batch(
                        root,
                        hydrograph_file,
                        root / "output",
                        static_feature_dir=terrain_dir,
                    )

            run_simulation.assert_not_called()

    def test_batch_rejects_missing_static_features_before_computation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            self._create_project(root)
            hydrograph_file = root / "hydrographs.txt"
            hydrograph_file.write_text("H1\n2\n3\n", encoding="utf-8")

            with patch(
                "data_generation.hec_ras_automation.run_hec_ras_simulation"
            ) as run_simulation:
                with self.assertRaisesRegex(FileNotFoundError, "terrain feature"):
                    run_simulation_batch(root, hydrograph_file, root / "output")

            run_simulation.assert_not_called()

    def test_com_controller_is_closed_when_status_polling_fails(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Flood_GNN.prj").write_text("Current Plan=p01\n")
            controller = MagicMock()
            controller.Compute_Complete.side_effect = RuntimeError("poll failed")

            com_client = MagicMock()
            com_client.Dispatch.return_value = controller
            with patch(
                "data_generation.hec_ras_automation.HAS_WIN32COM", True
            ), patch(
                "data_generation.hec_ras_automation.win32_client", com_client
            ):
                with self.assertRaisesRegex(RuntimeError, "poll failed"):
                    run_hec_ras_simulation(root, check_interval=0.001)

            controller.Project_Close.assert_called_once()
            controller.QuitRAS.assert_called_once()

    def test_com_timeout_cancels_compute_and_closes_controller(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "Flood_GNN.prj").write_text("Current Plan=p01\n")
            controller = MagicMock()
            controller.Compute_Complete.return_value = 0

            com_client = MagicMock()
            com_client.Dispatch.return_value = controller
            with patch(
                "data_generation.hec_ras_automation.HAS_WIN32COM", True
            ), patch(
                "data_generation.hec_ras_automation.win32_client", com_client
            ), patch(
                "data_generation.hec_ras_automation.time.monotonic",
                side_effect=[0.0, 1.0],
            ):
                with self.assertRaisesRegex(RuntimeError, "timed out"):
                    run_hec_ras_simulation(
                        root, timeout=0.5, check_interval=0.001
                    )

            controller.Compute_Cancel.assert_called_once()
            controller.Project_Close.assert_called_once()
            controller.QuitRAS.assert_called_once()


if __name__ == "__main__":
    unittest.main()
