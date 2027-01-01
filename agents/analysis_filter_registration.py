"""Read-only identity and calendar of the two frozen V26 filter comparisons."""
from hashlib import sha256
import json
from pathlib import Path


# Independent protocol digests published with def7daa. A caller-supplied
# digest can verify a local file but cannot establish preregistration.
_PINS = {
    "historical-2026-11": "48d70c34e03218e81e4748217f470468190fa56b5966ac06229ca8c3d2eba6ca",
    "forward-2027-01": "2fc607d06c77ce9ee48285ee8a4a5afdea38784047ce6ec7d52bae99fae99101",
}
_ROOT = Path(__file__).resolve().parents[1] / "docs" / "paper_room_trials" / "filters"


def source_version(modules):
    """Use the same manifest identity for a verified installation and a private restore."""
    return sha256(json.dumps(modules, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load():
    """Check the plans and all pinned modules once, without opening a price archive."""
    try:
        from agents import paper_room_filter_trial as filters, paper_room_trial as trial
    except ImportError:
        return {name: dict(state="MISSING") for name in _PINS}

    entries = {}
    for name, digest in _PINS.items():
        folder = _ROOT / name
        try:
            protocol = trial._read(folder / "protocol.json", digest, 32768)
            parent = protocol["plan_sha256"]
            plan = trial._read(folder / "plan.json", parent, 32768)
            expected = filters._protocol(plan, parent, protocol["registered_ms"])
            if trial._json(expected) != trial._json(protocol):
                raise ValueError("FILTER_PROTOCOL_CHANGED")
            version = source_version(plan["source_sha256"] | protocol["additional_source_sha256"])
            entries[name] = dict(protocol_sha256=digest, plan_sha256=parent, version_sha256=version,
                                 registered_ms=protocol["registered_ms"], timing=plan["timing"],
                                 training_start_ms=plan["training_start_ms"], test_start_ms=plan["test_start_ms"],
                                 end_exclusive_ms=plan["end_exclusive_ms"])
        except FileNotFoundError:
            entries[name] = dict(state="MISSING")
        except (ValueError, OSError, LookupError, TypeError, ArithmeticError, RecursionError):
            entries[name] = dict(state="MISMATCH")
    return entries


def status(entries, now, study=None, *, requested=False):
    """Calendar status is not evidence of capture, independent validation or approval."""
    rows = {}
    loaded = "UNAVAILABLE" if requested else "NONE"
    if study:
        loaded = "LOCAL" if study["captured_ms"] <= now else "UNAVAILABLE"
    for name, entry in entries.items():
        if "state" in entry:
            rows[name] = dict(entry)
            continue
        if now < entry["registered_ms"]:
            rows[name] = dict(state="BEFORE_REGISTRATION")
            continue
        phase = ("WAITING" if now < entry["training_start_ms"] else
                 "WARMUP" if now < entry["test_start_ms"] else
                 "TESTING" if now < entry["end_exclusive_ms"] else "ENDED")
        rows[name] = dict(entry, state=phase)
        if (loaded == "LOCAL" and phase == "ENDED"
                and study["captured_ms"] >= max(entry["registered_ms"], entry["end_exclusive_ms"])
                and all(study.get(k) == entry[k] for k in ("plan_sha256", "protocol_sha256", "version_sha256", "timing",
                                                       "test_start_ms", "end_exclusive_ms"))):
            loaded = name
    result = dict(windows=rows, report=loaded)
    # A clock rollback must withhold even the report identity. A module
    # version alone cannot distinguish two periods or two price captures.
    if study and loaded != "UNAVAILABLE" and "report_sha256" in study:
        result["artifact"] = {k: study[k] for k in ("version_sha256", "plan_sha256", "protocol_sha256",
                                                    "capture_sha256", "input_sha256", "report_sha256")}
    return result
