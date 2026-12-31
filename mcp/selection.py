import math
import re
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SelectionError(ValueError):
    """The selected data could not be retrieved or interpreted."""


class Coordinates(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class RelativeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hours: float = Field(gt=0, allow_inf_nan=False, description="Window length in hours.")
    end_at: Literal["now", "latest"] = Field(description="End at current UTC time or the latest model time.")


TimeRange = tuple[datetime, datetime]
Vertical = Literal["surface"]


def instant(value: str) -> datetime:
    pattern = r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})"
    if not re.fullmatch(pattern, value):
        raise ValueError("Expected an ISO 8601 timestamp with a UTC offset.")
    return datetime.fromisoformat(value).astimezone(UTC)


def utc_string(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def time_range_json(bounds: TimeRange | None) -> dict | None:
    return {"start": utc_string(bounds[0]), "end": utc_string(bounds[1])} if bounds else None


def resolve_window(
    start: str | None, end: str | None, relative: RelativeWindow | None, now: datetime,
) -> TimeRange | None:
    if relative is not None:
        if start is not None or end is not None:
            raise SelectionError("Supply either start and end or relative_window.")
        return relative_bounds(relative, now) if relative.end_at == "now" else None
    if start is not None and end is not None:
        try:
            first, last = instant(start), instant(end)
            if first <= last:
                return first, last
        except (TypeError, ValueError, OverflowError):
            pass
    raise SelectionError("Use ISO 8601 timestamps with UTC offsets and start at or before end.")


def relative_bounds(relative: RelativeWindow, end: datetime) -> TimeRange:
    try:
        return end - timedelta(hours=relative.hours), end
    except OverflowError as exc:
        raise SelectionError("The relative window is outside the supported calendar range.") from exc


def vertical_options(details: dict) -> dict | None:
    elevations = details.get("elevation")
    if elevations is None or elevations == []:
        return {"levels": [], "units": None, "positive": None, "surface": None} if "elevation" in details else None
    if not isinstance(elevations, list):
        return None
    try:
        levels = [float(level) for level in elevations]
        if not all(map(math.isfinite, levels)):
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    units, positive = details.get("elevation_units"), details.get("elevation_positive")
    surface = max(levels) if positive == "up" else min(levels) if positive == "down" else None
    return {"levels": levels, "units": units, "positive": positive, "surface": surface}


def supports_depth(options: dict, depth: float) -> bool:
    low, high = min(options["levels"]), max(options["levels"])
    if options["units"] == "sigma" and -1 <= low <= high <= 0:
        low, high = -1, 0
    return low <= depth <= high


def outside_bounds(details: dict, point: Coordinates) -> bool | None:
    bbox = details.get("bbox")
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        west, south, east, north = map(float, bbox)
        if not all(map(math.isfinite, (west, south, east, north))) or not -90 <= south <= north <= 90:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    span = east - west
    # Handle both 0–360 longitudes and bounds crossing the antimeridian.
    return not south <= point.lat <= north or (abs(span) < 360 and (point.lon - west) % 360 > span % 360)
