"""Predict and check initial level generation random states for HD2 build 25480438.

The schedule (which pass names the builder chose) and the number of retries
are observations. Neither the native per-pass states nor a historical scene
are inputs to the predictions.
"""

from stingray_hash import id_string64


def _uint(value, bits=32):
    return type(value) is int and 0 <= value < 1 << bits


def retry_seed(seed: int) -> int:
    """Seed for the next attempt after a failed generation pass."""
    if not _uint(seed):
        raise ValueError("Expected a uint32 level seed")
    # game.dll+F73FF2 and +F74F96 take the high word of one MMIX step.
    # InitLevel (+F71677) reinitializes the 64-bit state from the new u32.
    return ((seed * 0x5851f42d4c957f2d + 0x14057b7ef767814f) >> 32) & 0xffffffff


def pass_seed(seed: int, name: str) -> int:
    """Initial uint64 random state, before the pass consumes any random bits."""
    if not _uint(seed):
        raise ValueError("Expected a uint32 level seed")
    if not isinstance(name, str) or not name or not name.isascii() or "\0" in name:
        raise ValueError("Expected a nonempty ASCII pass name without NUL")
    # game.dll+F71DC0..F71E12. The add is 32-bit, then zero-extended
    # into the qword at +0x1990. Repeated names start from the same state.
    return (seed + (id_string64(name) >> 32)) & 0xffffffff


def verify_trace(trace: dict) -> dict:
    """Check an ordered pass_trace.json, including every failed attempt.

    'verified' applies only to the retry sequence and initial random states.
    The result records mismatched counts and up to eight counterexamples.
    """
    report = dict(verified=False, attempts=[], passes_checked=0, state_mismatches=0,
                  mismatches=[], issues=[])
    if not isinstance(trace, dict) or not _uint(trace.get("initial")):
        report["issues"].append("Missing or invalid initial level seed")
        return report
    expected = report["initial"] = trace["initial"]
    attempts = trace.get("attempts")
    if not isinstance(attempts, list) or not attempts:
        report["issues"].append("No generation attempts recorded")
        return report
    for index, attempt in enumerate(attempts):
        if not isinstance(attempt, dict) or not _uint(attempt.get("restarts")) or (
                attempt["restarts"] != index or not _uint(attempt.get("seed"))):
            report["issues"].append(f"Invalid or out-of-order attempt at index {index}")
            return report
        if attempt["seed"] != expected:
            report["issues"].append(f"Unexpected level seed at attempt {index}")
        # The pass array has stride 0x19B0 and count at +0x19B000.
        passes = attempt.get("passes")
        if not isinstance(passes, list) or not 1 <= len(passes) <= 256:
            report["issues"].append(f"Invalid pass count at attempt {index}")
            return report
        entry = dict(restarts=index, expected_seed=expected, observed_seed=attempt["seed"],
                     pass_count=len(passes), matching_states=0)
        report["attempts"].append(entry)
        for pos, row in enumerate(passes):
            if (not isinstance(row, dict) or not _uint(row.get("op")) or row["op"] > 0xbb
                    or not _uint(row.get("state"), 64)):
                report["issues"].append(f"Invalid pass at attempt {index}, pass {pos}")
                return report
            try:
                state = pass_seed(expected, row.get("name"))
            except ValueError as exc:
                report["issues"].append(f"Attempt {index}, pass {pos} - {exc}")
                return report
            report["passes_checked"] += 1
            if state == row["state"]:
                entry["matching_states"] += 1
            else:
                report["state_mismatches"] += 1
                if len(report["mismatches"]) < 8:
                    report["mismatches"].append(dict(attempt=index, index=pos, name=row["name"],
                                                     op=row["op"], expected=state, observed=row["state"]))
        expected = retry_seed(expected)
    report["verified"] = not report["issues"] and not report["state_mismatches"]
    return report
