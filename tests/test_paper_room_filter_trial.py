"""Offline registration, evidence binding and repeatability of paper comparisons."""
from datetime import datetime, timezone
from email.message import Message
from gzip import decompress
from hashlib import sha256
from http.client import parse_headers
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agents import paper_room_filter_trial as filters
from agents import paper_room_trial as trial
from agents import analysis_filter_registration as registry
from agents.analysis_accounts import snapshot
from agents.analysis_app import Research, filter_comparison, handler
from agents.analysis_peer_frame import frame
if __package__:
    from .test_paper_room_advisors import history
    from .test_paper_room_trial import page, stamp
else:
    from test_paper_room_advisors import history
    from test_paper_room_trial import page, stamp


def _parent(rows):
    """Preserve the exact input digest without the expensive parent model fit."""
    return dict(input_sha256=sha256(json.dumps(rows, sort_keys=True, allow_nan=False).encode()).hexdigest())


def _request(workspace, path, method="GET", encoding="identity"):
    """Exercise the actual HTTP response, including HEAD and gzip, without a socket."""
    request = object.__new__(workspace)
    request.path, request.command, request.request_version = path, method, "HTTP/1.1"
    request.headers = Message()
    request.headers["Accept-Encoding"] = encoding
    request.log_request = lambda *args: None
    request.wfile = BytesIO()
    getattr(request, "do_" + method)()
    request.wfile.seek(0)
    status = int(request.wfile.readline().split()[1])
    headers = parse_headers(request.wfile)
    return status, headers, request.wfile.read()


class RegisteredFilterTests(unittest.TestCase):
    # Independent byte digests from def7daa. Each protocol in turn pins its plan.
    root = Path(__file__).resolve().parents[1]/"docs"/"paper_room_trials"/"filters"
    pins = {
        "historical-2026-11": "48d70c34e03218e81e4748217f470468190fa56b5966ac06229ca8c3d2eba6ca",
        "forward-2027-01": "2fc607d06c77ce9ee48285ee8a4a5afdea38784047ce6ec7d52bae99fae99101",
    }

    def test_original_protocols_plans_and_all_31_sources(self):
        for name, digest in self.pins.items():
            with self.subTest(registration=name):
                folder = self.root/name
                saved = trial._read(folder/"protocol.json", digest, 32768)
                plan = trial._read(folder/"plan.json", saved["plan_sha256"], 32768)
                sources = {**plan["source_sha256"], **saved["additional_source_sha256"]}
                self.assertEqual(len(sources), 31)
                for module, expected in sources.items():
                    raw = Path(trial.__file__).with_name(module+".py").read_bytes()
                    self.assertEqual(sha256(raw).hexdigest(), expected, module)
                with patch.object(trial, "_now_ms", return_value=saved["registered_ms"]):
                    rebuilt = filters._protocol(plan, saved["plan_sha256"], saved["registered_ms"])
                self.assertEqual(trial._json(rebuilt), trial._json(saved))

    def test_substituted_edited_or_crlf_protocol_is_rejected(self):
        name = "forward-2027-01"
        swapped = self.root/"historical-2026-11"/"protocol.json"
        with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
            trial._read(swapped, self.pins[name], 32768)
        raw = (self.root/name/"protocol.json").read_bytes()
        edited = raw.replace(b'"entry_offset": 2', b'"entry_offset": 1', 1)
        self.assertEqual(sum(a != b for a, b in zip(raw, edited, strict=True)), 1)
        with TemporaryDirectory() as tmp:
            copy = Path(tmp)/"protocol.json"
            for variant in (edited, raw.replace(b"\n", b"\r\n")):
                copy.write_bytes(variant)
                with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
                    trial._read(copy, self.pins[name], 32768)

    def test_registered_forward_trial_rejects_one_ms_early_before_capture_access(self):
        name = "forward-2027-01"
        plan, protocol = self.root/name/"plan.json", self.root/name/"protocol.json"
        saved = trial._read(protocol, self.pins[name], 32768)
        parent = trial._read(plan, saved["plan_sha256"], 32768)
        with patch.object(trial, "_now_ms", return_value=parent["end_exclusive_ms"]-1), \
                patch.object(trial, "_read", wraps=trial._read) as read:
            with self.assertRaisesRegex(ValueError, "TRIAL_NOT_FINISHED"):
                filters.score(plan, saved["plan_sha256"], protocol, self.pins[name], object(), None)
        self.assertEqual({call.args[0] for call in read.call_args_list}, {plan, protocol})

    def test_registration_boundaries_and_workspace_clock_do_not_read_prices(self):
        name = "forward-2027-01"
        finish = stamp("2027-02-08")
        with patch.object(trial, "_now_ms", return_value=finish), \
                patch.object(trial, "_read", wraps=trial._read) as read, \
                patch.object(trial, "_fetch", side_effect=AssertionError("no network")), \
                patch.object(filters, "score", side_effect=AssertionError("no model fit")):
            entries = registry.load()
            start = entries[name]["registered_ms"]
            for boundary, before, at in (
                    (start, "BEFORE_REGISTRATION", "WAITING"), (stamp("2027-01-11"), "WAITING", "WARMUP"),
                    (stamp("2027-01-18"), "WARMUP", "TESTING"), (finish, "TESTING", "ENDED")):
                for offset, state in ((-1, before), (0, at)):
                    doc = registry.status(entries, boundary+offset)
                    self.assertEqual(doc["report"], "NONE")
                    self.assertEqual(doc["windows"][name]["state"], state)
            with self.assertRaisesRegex(ValueError, "^TRIAL_NOT_FINISHED$"):
                filter_comparison(self.root/name, self.pins[name], "0"*64, now_ms=finish-1)
            self.assertEqual({call.args[0].name for call in read.call_args_list}, {"plan.json", "protocol.json"})

    def test_self_consistent_changed_registration_remains_local(self):
        name = "forward-2027-01"
        now = stamp("2027-02-08")
        with patch.object(trial, "_now_ms", return_value=now):
            entries = registry.load()
            for key, digest in self.pins.items():
                self.assertEqual(entries[key]["protocol_sha256"], digest)
                stub = dict(entries[key], captured_ms=now)
                self.assertEqual(registry.status(entries, now, stub)["report"], key)
                other = dict(stub, version_sha256="0"*64)
                self.assertEqual(registry.status(entries, now, other)["report"], "LOCAL")
                self.assertEqual(registry.status(entries, now-1, stub)["report"], "UNAVAILABLE")
            entry = entries[name]
            parent = trial._read(self.root/name/"plan.json", entry["plan_sha256"], 32768)
            changed = trial._plan(parent["test_start_utc"], parent["registered_ms"]-1)
            digest = sha256(trial._json(changed)).hexdigest()
            protocol = filters._protocol(changed, digest, entry["registered_ms"]-1)
            self.assertEqual(protocol["timing"], "FUTURE_TEST_WINDOW")
            local = dict(entry, plan_sha256=digest, protocol_sha256=sha256(trial._json(protocol)).hexdigest(),
                         captured_ms=now)
            self.assertEqual(registry.status(entries, now, local)["report"], "LOCAL")

    def test_clock_rollback_withholds_study_even_at_known_url_then_restores_exact_bytes(self):
        # A separate test registration, closed in 2024, with only synthetic pages.
        name = "fixture"
        finish = stamp("2024-09-29")
        captured = now = finish + 1000
        clock = lambda: datetime.fromtimestamp(now/1000, timezone.utc)
        with TemporaryDirectory() as tmp, patch.object(trial, "_now_ms", return_value=captured):
            folder = Path(tmp)/name
            folder.mkdir()
            with patch.object(trial, "_now_ms", return_value=stamp("2024-08-31")):
                plan_digest = trial.register(folder/"plan.json", "2024-09-08")
                protocol = filters.register(folder/"plan.json", plan_digest, folder/"protocol.json")
            digest = trial.capture(folder/"plan.json", plan_digest, folder/"archive.json", fetch=page)
            args = (folder, protocol, digest)
            with patch.object(filters, "score", side_effect=AssertionError("future fit")):
                with self.assertRaisesRegex(ValueError, "^INVALID_TRIAL_CAPTURE$"):
                    filter_comparison(*args, now_ms=captured-1)
            with patch.object(registry, "_ROOT", Path(tmp)), patch.object(registry, "_PINS", {name: protocol}), \
                    patch.object(trial, "study", side_effect=_parent), \
                    patch.object(trial, "_screens", return_value={"reviewed":["LOW_SAMPLE"]}), \
                    patch("agents.paper_room_filter_study._period", return_value=[]):
                app = Research(history(trial.TRAIN_BARS), clock=clock, filter_trial=args)
        workspace = handler(app)
        plain = json.loads(app.trial_bytes)
        study = plain[0].pop("filter_study")
        self.assertEqual(study["captured_ms"], captured)
        for now, phase, visible in ((captured, "ENDED", True), (captured-1, "ENDED", False),
                                    (finish-1, "TESTING", False), (captured, "ENDED", True)):
            status, _, raw = _request(workspace, "/api/analysis")
            self.assertEqual(status, 200)
            report = json.loads(raw)
            registration = report["filter_registration"]
            self.assertEqual(registration["report"], name if visible else "UNAVAILABLE")
            if visible:
                self.assertEqual(registration["artifact"], {k: study[k] for k in (
                    "version_sha256", "plan_sha256", "protocol_sha256", "capture_sha256", "input_sha256", "report_sha256")})
                self.assertEqual(registration["windows"][name]["version_sha256"], study["version_sha256"])
            else:
                self.assertNotIn("artifact", registration)
                self.assertNotIn(study["report_sha256"].encode(), raw)
            self.assertEqual(registration["windows"][name]["state"], phase)
            path = report["trials_path"]
            self.assertEqual(path == app.trial_path, visible)
            status, _, raw = _request(workspace, path)
            self.assertEqual(status, 200)
            self.assertEqual(path, "/api/trials/" + sha256(raw).hexdigest())
            self.assertEqual(raw if visible else json.loads(raw), app.trial_bytes if visible else plain)
            for method in ("GET", "HEAD"):
                for encoding in ("identity", "gzip"):
                    status, headers, body = _request(workspace, app.trial_path, method, encoding)
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertEqual(status, 200 if visible else 404)
                    if not visible:
                        self.assertEqual((headers["Content-Length"], headers.get("Content-Encoding")), ("0", None))
                    if method == "HEAD" or not visible:
                        self.assertEqual(body, b"")
                    else:
                        self.assertEqual(decompress(body) if encoding == "gzip" else body, app.trial_bytes)

    def test_changed_source_and_missing_registration_are_not_verified(self):
        read = Path.read_bytes
        def changed(path):
            raw = read(path)
            return raw+b" " if path.name == "analysis_team.py" else raw
        with patch.object(trial, "_now_ms", return_value=stamp("2026-12-31")), \
                patch.object(Path, "read_bytes", new=changed):
            self.assertEqual(registry.load(), {name: {"state":"MISMATCH"} for name in self.pins})
        with TemporaryDirectory() as folder, patch.object(registry, "_ROOT", Path(folder)):
            self.assertEqual(registry.load(), {name: {"state":"MISSING"} for name in self.pins})

    def test_calendar_is_display_only_and_not_rechecked_from_disk_on_poll(self):
        now = stamp("2027-01-11")-1
        clock = lambda: datetime.fromtimestamp(now/1000, timezone.utc)
        with patch.object(trial, "_now_ms", return_value=now):
            app = Research(history(trial.TRAIN_BARS), clock=clock)
        with patch.object(registry, "load", side_effect=AssertionError("reloaded registry")):
            first = app.report()
            now += 1
            second = app.report()
        for value, phase in ((first,"WAITING"), (second,"WARMUP")):
            stripped = dict(value)
            registered = stripped.pop("filter_registration")
            self.assertEqual(registered["windows"]["forward-2027-01"]["state"], phase)
            self.assertEqual(snapshot(value), snapshot(stripped))
            self.assertEqual(frame(value), frame(stripped))
            self.assertNotIn(str(self.root), json.dumps(registered))
            self.assertFalse(value["orders_enabled"] or value["validated_edge"])
        self.assertEqual(first["trials_path"], second["trials_path"])
        self.assertNotIn(b"filter_registration", app.trial_bytes)


class RegistrationWindowTests(unittest.TestCase):
    """Check calendar separation, not profitability, data access or approval.

    A delayed replay and a paired filter both use their own parent's sample.
    Count that sample once, including warm-up, from the saved metadata only.
    Older registrations were made with different code and must not be refit.
    """

    def setUp(self):
        root = RegisteredFilterTests.root.parent
        self.plans = {p.relative_to(root): p.read_bytes() for pattern in
                      ("*.json", "filters/*/plan.json") for p in root.glob(pattern)}
        self.protocols = {p.relative_to(root): json.loads(p.read_bytes()) for pattern in
                          ("delayed/*.json", "filters/*/protocol.json") for p in root.glob(pattern)}

    def check_safety(self, path, saved):
        for key, required in trial.SAFETY.items():
            self.assertIs(saved.get(key), required, f"{path} {key}")
        self.assertIs(type(saved.get("registered_ms")), int, path)
        self.assertGreater(saved["registered_ms"], 0, path)

    def check_windows(self):
        for path, protocol in self.protocols.items():
            self.check_safety(path, protocol)
            delayed = path.parts[0] == "delayed"
            parent = Path(path.name) if delayed else path.with_name("plan.json")
            self.assertIn(parent, self.plans, path)
            self.assertEqual(protocol["version"], "PAPER_DELAY_TRIAL_1" if delayed else "PAPER_FILTER_TRIAL_1")
            self.assertEqual(protocol["plan_sha256"], sha256(self.plans[parent]).hexdigest(), path)
            plan = json.loads(self.plans[parent])
            self.check_safety(parent, plan)
            self.assertEqual(protocol["timing"], plan["timing"], path)
            self.assertLessEqual(plan["registered_ms"], protocol["registered_ms"], path)
            if plan["timing"] == "FUTURE_TEST_WINDOW":
                # Delayed trials freeze before testing. Filters freeze before training.
                deadline = plan["test_start_ms"] if delayed else plan["training_start_ms"]
                self.assertLess(protocol["registered_ms"], deadline, path)
            else:
                self.assertEqual(plan["timing"], "HISTORICAL", path)
                self.assertLessEqual(plan["end_exclusive_ms"], plan["registered_ms"], path)

        groups = {}
        for path, raw in self.plans.items():
            if path.parts[0] == "filters":
                self.assertIn(path.with_name("protocol.json"), self.protocols, path)
            plan = json.loads(raw)
            self.assertEqual(plan["version"], "PAPER_TRIAL_1", path)
            self.check_safety(path, plan)
            start, test, end = (plan[k] for k in ("training_start_ms", "test_start_ms", "end_exclusive_ms"))
            step = plan["interval_ms"]
            self.assertTrue(all(type(x) is int and x > 0 for x in (start, test, end, step)), path)
            self.assertEqual(start % step, 0, path)
            self.assertTrue(start < test < end, path)
            # A standalone parent has no dependent protocol to check its timing.
            if plan["timing"] == "HISTORICAL":
                self.assertGreaterEqual(plan["registered_ms"], end, path)
            else:
                self.assertEqual(plan["timing"], "FUTURE_TEST_WINDOW", path)
                self.assertLess(plan["registered_ms"], test, f"{path} future test")
            self.assertEqual(test - start, plan["training_bars"] * step, path)
            self.assertEqual(end - test, plan["folds"] * plan["test_bars_per_fold"] * step, path)
            key = plan["source"], plan["symbol"], step
            groups.setdefault(key, []).append((start, end, path))
        for windows in groups.values():
            windows.sort()
            for (_, end, earlier), (start, _, later) in zip(windows, windows[1:]):
                self.assertLessEqual(end, start, f"{earlier} and {later} overlap")

    def test_all_registered_windows_including_training(self):
        self.check_windows()
        self.assertEqual({p.parent.name for p in self.protocols if p.parts[0] == "filters"},
                         RegisteredFilterTests.pins.keys())

    def test_touching_windows_pass_but_one_reused_training_candle_fails(self):
        # Exercise the boundary independently of the UTC-date registration UI.
        last = max(map(json.loads, self.plans.values()), key=lambda p: p["end_exclusive_ms"])
        duration = last["end_exclusive_ms"] - last["training_start_ms"]

        def add(offset):
            dates = {key: last[key]+offset for key in ("training_start_ms", "test_start_ms", "end_exclusive_ms")}
            self.plans[Path("another.json")] = trial._json(dict(last, timing="FUTURE_TEST_WINDOW",
                                                                  registered_ms=dates["training_start_ms"]-1, **dates))

        add(duration)
        self.check_windows()
        add(duration - last["interval_ms"])
        with self.assertRaisesRegex(AssertionError, "another.json overlap"):
            self.check_windows()

    def test_registration_cannot_claim_live_authority_or_relabel_a_late_test(self):
        fixture = json.loads(next(iter(self.plans.values())))
        path = Path("other.json")
        for changes, detail in ((dict(orders_enabled=True), "orders_enabled"),
                                (dict(validated_edge=True), "validated_edge"),
                                (dict(timing="FUTURE_TEST_WINDOW", registered_ms=fixture["test_start_ms"]), "future test")):
            with self.subTest(changes=changes), patch.dict(self.plans):
                self.plans[path] = trial._json(dict(fixture, **changes))
                with self.assertRaisesRegex(AssertionError, detail):
                    self.check_windows()

    def test_orphan_missing_or_swapped_protocol_cannot_hide_a_window(self):
        delayed = Path("delayed/forward-2026-12.json")
        linked = Path("filters/forward-2027-01/protocol.json")
        for invalid in (delayed, linked):
            with self.subTest(path=invalid), patch.dict(self.protocols):
                self.protocols[invalid] = dict(self.protocols[invalid], plan_sha256="0"*64)
                with self.assertRaisesRegex(AssertionError, invalid.name):
                    self.check_windows()
        with patch.dict(self.plans), self.assertRaisesRegex(AssertionError, delayed.name):
            del self.plans[Path(delayed.name)]
            self.check_windows()
        with patch.dict(self.protocols), self.assertRaisesRegex(AssertionError, linked.name):
            del self.protocols[linked]
            self.check_windows()


class FilterTrialTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.plan, self.protocol, self.capture = [self.root / (k+".json") for k in ("plan", "protocol", "archive")]
        self.digest = trial.register(self.plan, "2024-09-08")
        self.prep = self.plan, self.digest, self.protocol
        self.pinned = filters.register(*self.prep)
        self.archive = trial.capture(self.plan, self.digest, self.capture, fetch=page)
        self.args = *self.prep, self.pinned, self.capture, self.archive

    def test_future_requires_early_freeze_and_closed_end_before_price_access(self):
        plan, other = self.root/"next", self.root/"new"
        with patch.object(trial, "_now_ms", return_value=stamp("2024-08-31")):
            digest = trial.register(plan, "2024-09-08")
            pinned = filters.register(plan, digest, other)
        with patch.object(trial, "_now_ms", return_value=stamp("2024-09-01")):
            with self.assertRaisesRegex(ValueError, "LATE_FILTER_REGISTRATION"):
                filters.register(plan, digest, self.root/"late")
        with patch.object(trial, "_now_ms", return_value=stamp("2024-09-29")-1), \
                patch.object(filters, "study", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "TRIAL_NOT_FINISHED"):
                filters.score(plan, digest, other, pinned, self.root/"absent", self.archive)

    def test_pinned_sources_and_pairing_cannot_be_replaced(self):
        with self.assertRaises(FileExistsError):
            filters.register(*self.prep)
        with patch.object(filters, "EXTRA", filters.EXTRA[:-1]):
            with self.assertRaisesRegex(ValueError, "FILTER_PROTOCOL_CHANGED"):
                filters.score(*self.args)
        with patch.object(trial, "score", return_value=dict(walk_forward={"input_sha256": "0"*64})):
            with self.assertRaisesRegex(ValueError, "UNPAIRED_FILTER_CAPTURE"):
                filters.score(*self.args)
        with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
            filter_comparison(self.root, self.pinned, "1"*64)
        self.capture.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_DIGEST_MISMATCH"):
            filters.score(*self.args)

    def test_projection_and_restore_require_reproducible_result(self):
        # Keep the real page parser and both digest comparisons. Substitute only
        # the expensive parent model fit and the study's opportunity generator.
        with patch.object(trial, "study", side_effect=_parent), \
                patch.object(trial, "_screens", return_value={"reviewed":["LOW_SAMPLE"]}), \
                patch("agents.paper_room_filter_study._period", return_value=[]):
            baseline = filters.score(*self.args)
            self.assertEqual((baseline["timing"], baseline["screen"]), ("HISTORICAL", "BLOCKED"))
            self.assertFalse(baseline["orders_enabled"] or baseline["strategy_approved"] or baseline["validated_edge"])
            self.assertFalse(baseline["used_for_book"] or baseline["weights_changed"] or baseline["independent_oos_verified"])
            projection = filter_comparison(self.root, self.pinned, self.archive)
            self.assertEqual(projection["comparison"]["totals"], baseline["comparison"]["totals"])
            self.assertEqual(registry.status(registry.load(), trial._now_ms(), projection)["report"], "LOCAL")
            for text in (str(self.root), '"pages"', '"cases"', '"limitations"'):
                self.assertNotIn(text, json.dumps(projection))
            original, restored = self.root/"report", self.root/"restored"
            digest = trial._write_new(original, baseline)
            self.assertEqual(projection["report_sha256"], digest)
            self.assertEqual(filters.restore(original, digest, restored, *self.args), digest)
            self.assertEqual(sha256(restored.read_bytes()).hexdigest(), projection["report_sha256"])
            self.assertEqual(restored.read_bytes(), original.read_bytes())
            with self.assertRaises(FileExistsError):
                filters.restore(original, digest, restored, *self.args)
            tampered = self.root/"changed"
            other = trial._write_new(tampered, dict(baseline, strategy_approved=True))
            with self.assertRaisesRegex(ValueError, "FILTER_REPLAY_MISMATCH"):
                filters.restore(tampered, other, self.root/"unauthorized", *self.args)
            self.assertFalse((self.root/"unauthorized").exists())

    def test_non_text_capture_page_disables_only_the_optional_comparison(self):
        capture = json.loads(self.capture.read_bytes())
        capture["pages"][0] = None
        raw = trial._json(capture)
        self.capture.write_bytes(raw)
        with patch.object(filters, "score", side_effect=AssertionError("invalid fit")), \
                self.assertLogs(level="WARNING"):
            app = Research(history(trial.TRAIN_BARS), filter_trial=(self.root, self.pinned, sha256(raw).hexdigest()))
        self.assertEqual(app.report()["filter_registration"]["report"], "UNAVAILABLE")
        self.assertNotIn(b"filter_study", app.trial_bytes)
        self.assertEqual(len(json.loads(app.trial_bytes)), 2)

    def test_saved_experiments_do_not_share_a_single_candle(self):
        root = Path(__file__).resolve().parents[1]/"docs"/"paper_room_trials"
        december = json.loads((root/"forward-2026-12.json").read_bytes())
        historical, forward = plans = [
            json.loads((root/"filters"/name/"plan.json").read_bytes())
            for name in ("historical-2026-11", "forward-2027-01")]
        self.assertLessEqual(historical["end_exclusive_ms"], december["training_start_ms"])
        self.assertLessEqual(december["end_exclusive_ms"], forward["training_start_ms"])
        for name, plan in zip(("historical-2026-11", "forward-2027-01"), plans):
            path = root/"filters"/name
            protocol = json.loads((path/"protocol.json").read_bytes())
            self.assertEqual(sha256((path/"plan.json").read_bytes()).hexdigest(), protocol["plan_sha256"])
            self.assertEqual(protocol["timing"], plan["timing"])
            if name.startswith("forward"):
                self.assertLess(protocol["registered_ms"], plan["training_start_ms"])
            else:
                self.assertGreaterEqual(plan["registered_ms"], plan["end_exclusive_ms"])
            self.assertFalse(plan["orders_enabled"] or protocol["weights_changed"])
