"""Convert the solo host's clock inputs to a scene generation context."""
import argparse
import json
import math
from pathlib import Path

from mission_objectives import _f32


def _u32(value, name):
    if type(value) is not int or not 0 <= value <= 0xffffffff:
        raise ValueError(f"Expected uint32 {name}")
    return value


def _server_time(base, sync):
    # LocalBackend +116840 adds whole seconds of Stopwatch.Elapsed to the
    # clock origin. If the actual HTTP response is available, prefer that
    # value and avoid estimating when the stopwatch was started.
    if set(sync) == {"frame", "secondsSinceStart"}:
        return _u32(sync["secondsSinceStart"], "secondsSinceStart")
    if set(sync) != {"frame", "backend_elapsed_ticks"}:
        raise ValueError("Each sync needs a frame and one clock value")
    ticks = sync["backend_elapsed_ticks"]
    if type(ticks) is not int or not 0 <= ticks < 1 << 63:
        raise ValueError("Expected nonnegative 100 ns elapsed ticks")
    return _u32(base + int(ticks / 10_000_000.), "backend time")


def _advance_clock(previous, target, dt):
    # +12CF3F1..+12CF4D0 and +12CFACE..+12CFB9B. The target has already
    # advanced this frame. The rate is single precision, the clocks double.
    error = target - previous
    if abs(error) >= 300.:
        return target
    if error < 0:
        rate = max(0., _f32((error + 10.) / 10.))
    else:
        rate = _f32(60. * min(1., _f32(error / 60.)))
    return previous + dt * rate


def clock_times(*, war_time_at_start, frame_seconds, syncs, first_sky_frame,
                synchronized_from_frame=0):
    """Return double-precision keyword arguments for sky_context and sky_units.

    Start at the first host synchronization. Frame indices identify clock
    updates consumed by the sky. End the sequence at the requested view.
    """
    base = _u32(war_time_at_start, "war_time_at_start")
    if not isinstance(frame_seconds, list) or not frame_seconds:
        raise ValueError("Expected a nonempty frame_seconds list")
    if _u32(first_sky_frame, "first_sky_frame") >= len(frame_seconds):
        raise ValueError("First sky update follows the requested view")
    if _u32(synchronized_from_frame, "synchronized_from_frame") > len(frame_seconds):
        raise ValueError("Invalid start of synchronized clock updates")
    if not isinstance(syncs, list) or not syncs:
        raise ValueError("Expected a sync at frame zero")
    updates = {}
    last = -1
    for sync in syncs:
        if not isinstance(sync, dict):
            raise ValueError("Expected a clock synchronization record")
        frame = _u32(sync.get("frame"), "sync frame")
        if frame <= last or frame >= len(frame_seconds) or (last < 0 and frame != 0):
            raise ValueError("Expected ordered sync frames starting at zero and ending by the view")
        updates[frame] = _server_time(base, sync)
        last = frame

    # The initial server response initializes both clocks. Subsequent
    # responses replace only the target before the corresponding update.
    target = current = 0.
    for frame, seconds in enumerate(frame_seconds):
        if type(seconds) not in (float, int) or not 0 <= seconds <= 3.4028234663852886e38:
            raise ValueError("Expected nonnegative finite float32 frame times")
        dt = _f32(seconds)
        target = updates.get(frame, target) + dt
        current = (target if frame == 0 or frame < synchronized_from_frame
                   else _advance_clock(current, target, dt))
        if frame == first_sky_frame:
            start = current
    if current < start:
        raise ValueError("War clock reset during the requested sky interval")
    return dict(sky_start_seconds=start, war_seconds=current)


def clock_context(*, territory_index, active_sky_slots=None, **clock):
    """Quantize only at the existing independent generator's millisecond boundary."""
    times = clock_times(**clock)
    origin = clock["war_time_at_start"]

    def elapsed(key):
        seconds = times[key] - origin
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Clock precedes the supplied session origin")
        return _u32(round(seconds * 1000), key)

    result = dict(war_time_at_start=origin, territory_index=_u32(territory_index, "territory_index"),
                  mission_start_elapsed_ms=elapsed("sky_start_seconds"),
                  view_elapsed_ms=elapsed("war_seconds"))
    if active_sky_slots is not None:
        if (not isinstance(active_sky_slots, list)
                or any(type(i) is not int or i not in range(4) for i in active_sky_slots)
                or len(set(active_sky_slots)) != len(active_sky_slots)):
            raise ValueError("Expected unique background slots in the range 0 to 3")
        result["active_sky_slots"] = active_sky_slots
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="Host clock input JSON")
    parser.add_argument("--output", required=True, type=Path, help="New --context file")
    args = parser.parse_args()
    try:
        result = clock_context(**json.loads(args.source.read_bytes()))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(result, output, indent=2)
            output.write("\n")
    except (OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
