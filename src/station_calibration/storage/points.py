# SPDX-FileCopyrightText: 2026 Forschungszentrum Jülich GmbH
# SPDX-License-Identifier: Apache-2.0

"""Point-cache serialization."""

__all__ = [
    "store_all_points",
    "load_all_points",
    "load_all_points_with_covariances",
    "load_all_points_with_metadata",
]

from pathlib import Path

import csv
import io

import numpy as np

from ..atomic import atomic_write_text
from ..models import EdgeMethod

_HEADER = [
    "Xr",
    "Yr",
    "Zr",
    "Xc",
    "Yc",
    "radius",
    "sigma border",
    "image height",
    "image width",
    "nozzle_direction",
    "center_cov_xx",
    "center_cov_xy",
    "center_cov_yy",
    "binary_radius",
    "edge_method",
    "fallback_reason",
]

# The first ten columns are the stable original schema.  The next three are the
# optional covariance block.  The final three record the edge-method provenance
# introduced with the sub-pixel fallback audit.


def _covariance_columns(
    center_covariances: np.ndarray | None,
    n_points: int,
) -> np.ndarray:
    """Return (N, 3) centre-covariance columns, using NaN when unavailable."""
    if center_covariances is None:
        return np.full((n_points, 3), np.nan, dtype=np.float64)

    covariance = np.asarray(center_covariances, dtype=np.float64)
    if covariance.shape == (n_points, 2, 2):
        return np.column_stack(
            (
                covariance[:, 0, 0],
                covariance[:, 0, 1],
                covariance[:, 1, 1],
            )
        )
    if covariance.shape == (n_points, 3):
        return covariance
    raise ValueError(
        "center_covariances must have shape "
        f"({n_points}, 2, 2) or ({n_points}, 3), got {covariance.shape}"
    )


def _optional_float_column(
    values: np.ndarray | None,
    n_points: int,
    name: str,
) -> np.ndarray:
    """Normalise an optional per-row float column to length ``n_points``."""
    if values is None:
        return np.full(n_points, np.nan, dtype=np.float64)
    column = np.asarray(values, dtype=np.float64).reshape(-1)
    if column.size != n_points:
        raise ValueError(
            f"{name} must have one value per point, got {column.size} "
            f"for {n_points} points"
        )
    return column


def _optional_text_column(
    values,
    n_points: int,
    name: str,
    *,
    default: str = "",
) -> list[str]:
    """Normalise an optional per-row text column to length ``n_points``."""
    if values is None:
        return [default] * n_points
    if isinstance(values, str):
        if n_points != 1:
            raise ValueError(
                f"{name} must have one value per point, got a single string "
                f"for {n_points} points"
            )
        values = [values]
    items = list(values)
    if len(items) != n_points:
        raise ValueError(
            f"{name} must have one value per point, got {len(items)} "
            f"for {n_points} points"
        )
    return [
        default if item is None or not str(item).strip() else _single_line(item)
        for item in items
    ]


def _single_line(value: object) -> str:
    """Collapse tabs and line breaks so a text column stays one TSV cell."""
    return " ".join(str(value).replace("\t", " ").splitlines()).strip()


def store_all_points(file: Path,
                     robot_positions: np.ndarray,
                     center_points: np.ndarray,
                     radii: np.ndarray,
                     sigmas: np.ndarray,
                     image_sizes: np.ndarray,
                     directions: np.ndarray,
                     center_covariances: np.ndarray | None = None,
                     binary_radii: np.ndarray | None = None,
                     edge_methods=None,
                     fallback_reasons=None) -> None:
    """Store all extracted data, including optional provenance columns.

    ``binary_radii``, ``edge_methods`` and ``fallback_reasons`` are optional so
    callers written before the provenance columns keep working.  A row written
    without them is labelled ``edge_method = unknown``.
    """
    robot_positions = np.asarray(robot_positions, dtype=np.float64)
    center_points = np.asarray(center_points, dtype=np.float64)
    radii = np.asarray(radii, dtype=np.float64).reshape(-1)
    sigmas = np.asarray(sigmas, dtype=np.float64).reshape(-1)
    image_sizes = np.asarray(image_sizes, dtype=np.float64)
    directions = np.asarray(directions).reshape(-1)

    n_points = len(robot_positions)
    if center_points.shape != (n_points, 2):
        raise ValueError(
            "center_points must have shape "
            f"({n_points}, 2), got {center_points.shape}"
        )
    if image_sizes.shape != (n_points, 2):
        raise ValueError(
            "image_sizes must have shape "
            f"({n_points}, 2), got {image_sizes.shape}"
        )
    if radii.size != n_points or sigmas.size != n_points:
        raise ValueError(
            "radii and sigmas must have one value per point, got "
            f"{radii.size} and {sigmas.size} for {n_points} points"
        )
    if directions.size != n_points:
        raise ValueError(
            f"directions must have one value per point, got {directions.size} "
            f"for {n_points} points"
        )

    covariance_columns = _covariance_columns(center_covariances, n_points)
    invalid_rows = ~np.isfinite(radii) | ~np.isfinite(sigmas)
    covariance_columns[invalid_rows] = np.nan

    binary_radii = _optional_float_column(
        binary_radii,
        n_points,
        "binary_radii",
    )
    edge_methods = _optional_text_column(
        edge_methods,
        n_points,
        "edge_methods",
        default=EdgeMethod.UNKNOWN.value,
    )
    fallback_reasons = _optional_text_column(
        fallback_reasons,
        n_points,
        "fallback_reasons",
        default="",
    )

    rows = [
        [
            float(robot_positions[index, 0]),
            float(robot_positions[index, 1]),
            float(robot_positions[index, 2]),
            float(center_points[index, 0]),
            float(center_points[index, 1]),
            float(radii[index]),
            float(sigmas[index]),
            float(image_sizes[index, 0]),
            float(image_sizes[index, 1]),
            int(directions[index]),
            float(covariance_columns[index, 0]),
            float(covariance_columns[index, 1]),
            float(covariance_columns[index, 2]),
            float(binary_radii[index]),
            edge_methods[index],
            fallback_reasons[index],
        ]
        for index in range(n_points)
    ]

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter="\t", lineterminator="\n")
    writer.writerow(_HEADER)
    writer.writerows(rows)
    atomic_write_text(file, buffer.getvalue())


def _read_table(file: Path) -> tuple[list[str], list[list[str]]]:
    """Return the header and non-empty rows of a point cache."""
    with file.open(mode="r", newline="", encoding="utf-8") as f:
        reader = csv.reader(f, delimiter="\t")
        try:
            header = next(reader)
        except StopIteration:
            return [], []
        rows = [
            row for row in reader if any(cell.strip() for cell in row)
        ]
    return [cell.strip() for cell in header], rows


def _column_index(header: list[str], name: str) -> int | None:
    try:
        return header.index(name)
    except ValueError:
        return None


def _numeric_column(
    header: list[str],
    rows: list[list[str]],
    name: str,
    *,
    default: float = np.nan,
    required: bool = False,
) -> np.ndarray:
    """Read one numeric column, keeping NaN for missing optional values."""
    index = _column_index(header, name)
    values = np.full(len(rows), default, dtype=np.float64)
    if index is None:
        if required:
            raise ValueError(f"point cache is missing required column {name!r}")
        return values

    for row_index, row in enumerate(rows):
        if index >= len(row) or not row[index].strip():
            if required:
                raise ValueError(
                    f"point cache column {name!r} is empty at row "
                    f"{row_index + 2}"
                )
            continue
        try:
            values[row_index] = float(row[index])
        except (TypeError, ValueError) as exc:
            if required:
                raise ValueError(
                    f"point cache column {name!r} is not numeric at row "
                    f"{row_index + 2}: {row[index]!r}"
                ) from exc
    return values


def _text_column(
    header: list[str],
    rows: list[list[str]],
    name: str,
    *,
    default: str = "",
) -> np.ndarray:
    """Read one text column, returning ``default`` for missing cells."""
    index = _column_index(header, name)
    values = np.full(len(rows), default, dtype=object)
    if index is None:
        return values
    for row_index, row in enumerate(rows):
        if index < len(row) and row[index].strip():
            values[row_index] = row[index].strip()
    return values


def _unpack_columns(
    header: list[str],
    rows: list[list[str]],
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Unpack the stable first ten columns of a point cache."""
    robot_positions = np.column_stack(
        [
            _numeric_column(header, rows, name, required=True)
            for name in ("Xr", "Yr", "Zr")
        ]
    )
    center_points = np.column_stack(
        [
            _numeric_column(header, rows, name, required=True)
            for name in ("Xc", "Yc")
        ]
    )
    radii = _numeric_column(header, rows, "radius", required=True)
    sigmas = _numeric_column(header, rows, "sigma border", required=True)
    image_sizes = np.column_stack(
        [
            _numeric_column(header, rows, name, required=True)
            for name in ("image height", "image width")
        ]
    )
    directions = _numeric_column(
        header,
        rows,
        "nozzle_direction",
        required=True,
    ).astype(np.int8)
    return robot_positions, center_points, radii, sigmas, image_sizes, directions


def _load_covariances(
    header: list[str],
    rows: list[list[str]],
) -> np.ndarray:
    """Read the optional symmetric 2x2 centre covariance."""
    n_points = len(rows)
    center_covariances = np.full((n_points, 2, 2), np.nan, dtype=np.float64)
    xx = _numeric_column(header, rows, "center_cov_xx")
    xy = _numeric_column(header, rows, "center_cov_xy")
    yy = _numeric_column(header, rows, "center_cov_yy")
    center_covariances[:, 0, 0] = xx
    center_covariances[:, 0, 1] = xy
    center_covariances[:, 1, 0] = xy
    center_covariances[:, 1, 1] = yy
    return center_covariances


def load_all_points(
    file: Path,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Load stored all extracted data (without the optional extra columns)."""
    header, rows = _read_table(file)
    return _unpack_columns(header, rows)


def load_all_points_with_covariances(
    file: Path,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Load the cache including optional per-observation centre covariances.

    The seventh return value has shape ``(N, 2, 2)``.  Caches written before
    covariance support contain only the first ten columns; those covariances are
    returned as ``nan`` so callers can fall back to an unweighted fit.
    """
    header, rows = _read_table(file)
    unpacked = _unpack_columns(header, rows)
    center_covariances = _load_covariances(header, rows)
    return (*unpacked, center_covariances)


def load_all_points_with_metadata(
    file: Path,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
]:
    """Load the cache including covariance and edge-method provenance.

    ``binary_radii`` is ``NaN`` when the column is absent.  ``edge_methods`` and
    ``fallback_reasons`` fall back to ``"unknown"`` and ``""`` for legacy
    caches, so callers can keep loading old files without special cases.
    """
    header, rows = _read_table(file)
    unpacked = _unpack_columns(header, rows)
    center_covariances = _load_covariances(header, rows)
    binary_radii = _numeric_column(header, rows, "binary_radius")
    edge_methods = _text_column(
        header,
        rows,
        "edge_method",
        default=EdgeMethod.UNKNOWN.value,
    )
    fallback_reasons = _text_column(
        header,
        rows,
        "fallback_reason",
        default="",
    )
    return (
        *unpacked,
        center_covariances,
        binary_radii,
        edge_methods,
        fallback_reasons,
    )
