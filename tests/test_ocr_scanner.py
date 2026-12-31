import logging
import sys
from threading import Thread
from types import SimpleNamespace

import pytest

from ocr_scanner import OCRScanner


def test_scanner_requires_stable_reads_and_emits_a_match_once(caplog):
    emitted = []
    scanner = OCRScanner(
        lambda: {},
        lambda left, right: emitted.append((left, right))
        or {"index": 3, "division": "Makuuchi", "matchNo": 4},
        logging.getLogger("test-ocr"),
    )

    assert scanner.observe(" 大喜翔 ", "栃幸大", stable_readings=2) is None
    assert scanner.status()["state"] == "confirming"
    state = scanner.observe("大喜翔", " 栃幸大 ", stable_readings=2)
    assert state == {"index": 3, "division": "Makuuchi", "matchNo": 4}
    assert scanner.status()["state"] == "matched"
    assert scanner.status()["lastAction"] == "Matched 大喜翔 to Makuuchi bout 4."
    assert emitted == [("大喜翔", "栃幸大")]

    assert scanner.observe("大喜翔", "栃幸大", stable_readings=2) is None
    assert scanner.status()["state"] == "matched"
    assert emitted == [("大喜翔", "栃幸大")]


def test_scanner_can_detect_the_same_names_after_a_detection_reset():
    emitted = []
    scanner = OCRScanner(
        lambda: {},
        lambda left, right: emitted.append((left, right)) or {"index": 0},
        logging.getLogger("test-ocr"),
    )

    scanner.observe("大喜翔", "栃幸大", stable_readings=1)
    scanner.reset_detection()
    scanner.observe("大喜翔", "栃幸大", stable_readings=1)

    assert emitted == [("大喜翔", "栃幸大"), ("大喜翔", "栃幸大")]


def test_scanner_resets_stability_when_names_change_or_disappear():
    emitted = []
    scanner = OCRScanner(
        lambda: {},
        lambda left, right: emitted.append((left, right)) or {"index": 1},
        logging.getLogger("test-ocr"),
    )

    scanner.observe("大喜翔", "栃幸大", stable_readings=2)
    scanner.observe("藤天晴", "夢道鵬", stable_readings=2)
    scanner.observe("", "夢道鵬", stable_readings=2)
    scanner.observe("藤天晴", "夢道鵬", stable_readings=2)

    assert emitted == []
    assert scanner.status()["state"] == "confirming"


@pytest.mark.parametrize(
    ("detections", "expected"),
    [
        ((("大喜翔", 0.8), ("読めない", 0.2)), ("大喜翔", "")),
        ((("読めない", 0.2), ("栃幸大", 0.8)), ("", "栃幸大")),
    ],
)
def test_scanner_accepts_either_name_when_only_one_side_meets_confidence(
    monkeypatch, detections, expected
):
    emitted = []
    settings = {
        "control": {"mode": "automated"},
        "ocr": {
            "enabled": True,
            "stable_readings": 1,
            "minimum_confidence": 0.5,
            "interval_seconds": 0.01,
            "layout_box": {"x": 0, "y": 0, "width": 20, "height": 20},
        },
    }

    def on_match(left, right):
        emitted.append((left, right))
        scanner._stop.set()
        return {"index": 4}

    scanner = OCRScanner(lambda: settings, on_match, logging.getLogger("test-ocr"))
    monkeypatch.setattr(
        scanner,
        "_capture_and_read",
        lambda current_settings: (*detections, ("大相撲", 0.9)),
    )

    # _run loops until the stop event is set, so a mismatch must fail the test
    # instead of blocking the suite forever.
    runner = Thread(target=scanner._run, name="test-ocr-run", daemon=True)
    runner.start()
    runner.join(timeout=5)
    if runner.is_alive():
        scanner.stop()
    assert not runner.is_alive(), "scanner._run did not stop after a matched bout"

    assert emitted == [expected]
    assert scanner.status()["state"] == "matched"
    assert scanner.status()["matchedBout"]["index"] == 4


def test_scanner_ignores_names_when_the_layout_check_is_not_detected(monkeypatch):
    settings = {
        "control": {"mode": "automated"},
        "ocr": {
            "enabled": True,
            "stable_readings": 1,
            "minimum_confidence": 0.5,
            "interval_seconds": 0.01,
            "layout_box": {"x": 0, "y": 0, "width": 20, "height": 20},
        },
    }
    emitted = []
    scanner = OCRScanner(
        lambda: settings,
        lambda left, right: emitted.append((left, right)) or {"index": 0},
        logging.getLogger("test-ocr-layout"),
    )

    def read_without_layout(current_settings):
        scanner._stop.set()
        return ("大喜翔", 0.9), ("", 0.0), ("", 0.0)

    monkeypatch.setattr(scanner, "_capture_and_read", read_without_layout)
    runner = Thread(target=scanner._run, name="test-ocr-layout-run", daemon=True)
    runner.start()
    runner.join(timeout=5)

    assert not runner.is_alive()
    assert emitted == []
    assert scanner.status()["state"] == "layout-not-detected"
    assert scanner.status()["left"] == "大喜翔"


def test_scanner_waits_for_layout_calibration_before_matching(monkeypatch):
    settings = {
        "control": {"mode": "automated"},
        "ocr": {
            "enabled": True,
            "stable_readings": 1,
            "minimum_confidence": 0.5,
            "interval_seconds": 0.01,
        },
    }
    scanner = OCRScanner(
        lambda: (scanner._stop.set() or settings),
        lambda left, right: {"index": 0},
        logging.getLogger("test-ocr-layout"),
    )

    def unexpected_read(current_settings):
        pytest.fail("OCR should not read names before layout calibration")

    monkeypatch.setattr(scanner, "_capture_and_read", unexpected_read)
    scanner._run()

    assert scanner.status()["state"] == "layout-not-calibrated"


def test_scanner_reports_unmatched_names_and_callback_errors(caplog):
    logger = logging.getLogger("test-ocr-errors")
    unmatched = OCRScanner(lambda: {}, lambda left, right: None, logger)

    unmatched.observe("大喜翔", "栃幸大", stable_readings=1)
    assert unmatched.status()["state"] == "unmatched"
    assert unmatched.status()["matchedBout"] is None
    last_action = unmatched.status()["lastAction"]
    unmatched.observe("", "", stable_readings=1)
    assert unmatched.status()["lastAction"] == last_action

    def fail_lookup(left, right):
        raise RuntimeError("lookup failed")

    failed = OCRScanner(lambda: {}, fail_lookup, logger)
    with caplog.at_level(logging.ERROR, logger="test-ocr-errors"):
        failed.observe("大喜翔", "栃幸大", stable_readings=1)

    assert failed.status()["state"] == "error"
    assert failed.status()["error"] == "lookup failed"
    assert "OCR match lookup failed" in caplog.text


def test_reader_is_cpu_only_and_limits_torch_threads(monkeypatch):
    reader_options = {}
    thread_limits = []
    expected_reader = object()

    def make_reader(languages, **options):
        reader_options["languages"] = languages
        reader_options.update(options)
        return expected_reader

    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=make_reader))
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(set_num_threads=thread_limits.append),
    )
    scanner = OCRScanner(lambda: {}, lambda left, right: None, logging.getLogger("test-ocr"))

    assert scanner._load_reader() is expected_reader
    assert reader_options == {"languages": ["ja"], "gpu": False, "verbose": False}
    assert thread_limits == [2]
