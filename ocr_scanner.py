"""CPU-based OCR capture and stable match-detection loop."""

from __future__ import annotations

import logging
from threading import Event, RLock, Thread
from typing import Any, Callable


class OCRScanner:
    def __init__(
        self,
        get_settings: Callable[[], dict[str, Any]],
        on_match: Callable[[str, str], dict[str, Any] | None],
        logger: logging.Logger,
    ) -> None:
        self.get_settings = get_settings
        self.on_match = on_match
        self.logger = logger
        self._stop = Event()
        self._reset_requested = Event()
        self._lock = RLock()
        self._thread: Thread | None = None
        self._reader: Any | None = None
        self._candidate: tuple[str, str] | None = None
        self._candidate_count = 0
        self._last_emitted: tuple[str, str] | None = None
        self._last_screenshot: Any | None = None
        self._status: dict[str, Any] = {
            "state": "stopped",
            "left": "",
            "right": "",
            "leftConfidence": None,
            "rightConfidence": None,
            "error": None,
            "matchedBout": None,
            "lastAction": "No stable OCR match has been checked yet.",
        }

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = Thread(target=self._run, name="sumo-ocr-scanner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2)
        self._set_status(state="stopped")

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def reset_detection(self) -> None:
        self._reset_requested.set()

    def _reset_detection_if_requested(self) -> None:
        if self._reset_requested.is_set():
            self._candidate = None
            self._candidate_count = 0
            self._last_emitted = None
            self._reset_requested.clear()

    def _set_status(self, **values: Any) -> None:
        with self._lock:
            self._status.update(values)

    @staticmethod
    def normalize_text(text: str) -> str:
        return "".join(text.split())

    def observe(
        self,
        left: str,
        right: str,
        stable_readings: int,
    ) -> dict[str, Any] | None:
        self._reset_detection_if_requested()
        pair = (self.normalize_text(left), self.normalize_text(right))
        if not any(pair):
            self._candidate = None
            self._candidate_count = 0
            self._set_status(
                state="reading",
                left=pair[0],
                right=pair[1],
                leftConfidence=None,
                rightConfidence=None,
                error=None,
                matchedBout=None,
            )
            return None

        if pair == self._candidate:
            self._candidate_count += 1
        else:
            self._candidate = pair
            self._candidate_count = 1
        if self._candidate_count < stable_readings:
            self._set_status(
                state="confirming",
                left=pair[0],
                right=pair[1],
                leftConfidence=None,
                rightConfidence=None,
                error=None,
                matchedBout=None,
            )
            return None
        if pair == self._last_emitted:
            return None

        self._last_emitted = pair
        self._set_status(
            state="recognized",
            left=pair[0],
            right=pair[1],
            leftConfidence=None,
            rightConfidence=None,
            error=None,
        )
        try:
            state = self.on_match(*pair)
        except Exception as error:
            self.logger.exception("OCR match lookup failed")
            self._set_status(
                state="error",
                error=str(error),
                lastAction=f"OCR schedule lookup failed: {error}",
            )
            return None
        if state is None:
            self._set_status(
                state="unmatched",
                error="Recognized names were not found together in the loaded bout schedule.",
                matchedBout=None,
                lastAction=(
                    f"OCR read {pair[0] or 'unread'} vs {pair[1] or 'unread'}, "
                    "but could not identify one matching scheduled bout."
                ),
            )
            return None
        matched_bout = {
            "division": state.get("division"),
            "matchNo": state.get("matchNo"),
            "index": state.get("index"),
        }
        self._set_status(
            state="matched",
            error=None,
            matchedBout=matched_bout,
            lastAction=(
                f"Automatically advanced to day {state['settings']['day']} after "
                "confirming five distinct next-day bouts; "
                if state.get("_ocrDayAutoCorrected")
                else ""
            )
            + (
                f"Matched {pair[0] or pair[1]} to {matched_bout['division']} "
                f"bout {matched_bout['matchNo']}."
            ),
        )
        return state

    def _load_reader(self) -> Any:
        if self._reader is None:
            try:
                import easyocr
                import torch
            except ImportError as error:
                raise RuntimeError(
                    'OCR packages are missing. Install them with: '
                    r'.\.venv\Scripts\python.exe -m pip install -e ".[ocr]"'
                ) from error
            torch.set_num_threads(2)
            self._reader = easyocr.Reader(["ja"], gpu=False, verbose=False)
        return self._reader

    def set_last_screenshot(self, frame: Any) -> None:
        with self._lock:
            self._last_screenshot = frame

    def get_last_screenshot(self) -> Any | None:
        with self._lock:
            return self._last_screenshot

    def read_crops_from_frame(
        self,
        frame: Any,
        capture_region: dict[str, int],
        name_boxes: dict[str, dict[str, int]],
        frame_is_full_monitor: bool = True,
    ) -> tuple[tuple[str, float, bytes], tuple[str, float, bytes]]:
        """Run OCR on explicit name box coordinates from an existing image frame."""
        try:
            import mss.tools
        except ImportError as error:
            raise RuntimeError(
                'Screen-capture packages are missing. Install them with: '
                r'.\.venv\Scripts\python.exe -m pip install -e ".[ocr]"'
            ) from error

        if frame_is_full_monitor:
            cap_x = capture_region["x"]
            cap_y = capture_region["y"]
            cap_w = capture_region["width"]
            cap_h = capture_region["height"]
            sub_frame = frame[cap_y : cap_y + cap_h, cap_x : cap_x + cap_w]
        else:
            sub_frame = frame

        if sub_frame.size == 0:
            raise RuntimeError("Capture region produced an empty image frame.")

        crops, all_readings = self._read_name_boxes(sub_frame, name_boxes)
        detected: list[tuple[str, float, bytes]] = []
        for crop, readings in zip(crops, all_readings):
            text, conf = self._best_reading(readings)
            try:
                png_bytes = mss.tools.to_png(crop.tobytes(), (crop.shape[1], crop.shape[0]))
            except Exception:
                png_bytes = b""
            detected.append((text, conf, png_bytes or b""))

        return detected[0], detected[1]

    def read_layout_crop_from_frame(
        self,
        frame: Any,
        capture_region: dict[str, int],
        layout_box: dict[str, int],
        frame_is_full_monitor: bool = True,
    ) -> tuple[str, float, bytes]:
        """OCR the calibrated layout-check crop from an existing image frame."""
        try:
            import mss.tools
        except ImportError as error:
            raise RuntimeError(
                'Screen-capture packages are missing. Install them with: '
                r'.\.venv\Scripts\python.exe -m pip install -e ".[ocr]"'
            ) from error

        if frame_is_full_monitor:
            cap_x = capture_region["x"]
            cap_y = capture_region["y"]
            sub_frame = frame[
                cap_y : cap_y + capture_region["height"],
                cap_x : cap_x + capture_region["width"],
            ]
        else:
            sub_frame = frame
        if sub_frame.size == 0:
            raise RuntimeError("Capture region produced an empty image frame.")

        crop = self._crop_box(sub_frame, layout_box, "layout")
        text, confidence = self._best_reading(self._read_box(crop))
        try:
            png_bytes = mss.tools.to_png(crop.tobytes(), (crop.shape[1], crop.shape[0]))
        except Exception:
            png_bytes = b""
        return text, confidence, png_bytes or b""

    def capture_and_read_with_boxes(
        self,
        monitor_number: int,
        capture_region: dict[str, int],
        name_boxes: dict[str, dict[str, int]],
    ) -> tuple[tuple[str, float], tuple[str, float]]:
        """Capture and OCR using explicit coordinates instead of reading from settings."""
        frame = self._capture_frame(monitor_number, capture_region)

        left, right = self.read_crops_from_frame(
            frame, capture_region, name_boxes, frame_is_full_monitor=False
        )
        return (left[0], left[1]), (right[0], right[1])

    def capture_layout_with_box(
        self,
        monitor_number: int,
        capture_region: dict[str, int],
        layout_box: dict[str, int],
    ) -> tuple[str, float]:
        """Capture and OCR a layout-check box using explicit coordinates."""
        frame = self._capture_frame(monitor_number, capture_region)
        text, confidence, _ = self.read_layout_crop_from_frame(
            frame, capture_region, layout_box, frame_is_full_monitor=False
        )
        return text, confidence

    def capture_crops(
        self, settings: dict[str, Any]
    ) -> tuple[
        tuple[str, float, bytes],
        tuple[str, float, bytes],
        tuple[str, float, bytes],
    ]:
        """Capture name and layout-check crops, returning text, confidence, and PNG."""
        ocr_settings = settings["ocr"]
        frame = self._capture_frame(
            monitor_number=ocr_settings["monitor"],
            capture_region=ocr_settings["capture_regions"]["scoresheet"],
        )
        crops, all_readings = self._read_name_boxes(frame, ocr_settings["name_boxes"])
        detected = [
            (*self._best_reading(readings), self._encode_png(crop))
            for crop, readings in zip(crops, all_readings)
        ]
        layout_box = ocr_settings.get("layout_box")
        layout = (
            self.read_layout_crop_from_frame(
                frame,
                ocr_settings["capture_regions"]["scoresheet"],
                layout_box,
                frame_is_full_monitor=False,
            )
            if layout_box is not None
            else ("", 0.0, b"")
        )
        return detected[0], detected[1], layout

    def _capture_and_read(
        self, settings: dict[str, Any]
    ) -> tuple[tuple[str, float], tuple[str, float], tuple[str, float]]:
        ocr_settings = settings["ocr"]
        frame = self._capture_frame(
            monitor_number=ocr_settings["monitor"],
            capture_region=ocr_settings["capture_regions"]["scoresheet"],
        )
        _, all_readings = self._read_name_boxes(frame, ocr_settings["name_boxes"])
        detected = [self._best_reading(readings) for readings in all_readings]
        layout_box = ocr_settings.get("layout_box")
        layout = (
            self._best_reading(
                self._read_box(self._crop_box(frame, layout_box, "layout"))
            )
            if layout_box is not None
            else ("", 0.0)
        )
        return detected[0], detected[1], layout

    def _capture_frame(
        self, monitor_number: int, capture_region: dict[str, int]
    ) -> Any:
        """Capture a single frame from the selected monitor and return a numpy array.

        This consolidates the mss/numpy capture path shared by
        ``capture_and_read_with_boxes``, ``capture_crops``, and
        ``_capture_and_read``.
        """
        try:
            import mss
            import numpy as np
        except ImportError as error:
            raise RuntimeError(
                'Screen-capture packages are missing. Install them with: '
                r'.\.venv\Scripts\python.exe -m pip install -e ".[ocr]"'
            ) from error

        with mss.mss() as capture:
            monitors = capture.monitors
            if monitor_number >= len(monitors):
                raise RuntimeError(
                    f"OCR monitor {monitor_number} is unavailable; this computer has "
                    f"{max(0, len(monitors) - 1)} configured monitor(s)."
                )
            monitor = monitors[monitor_number]
            if (
                capture_region["x"] + capture_region["width"] > monitor["width"]
                or capture_region["y"] + capture_region["height"] > monitor["height"]
            ):
                raise RuntimeError(
                    "ocr.capture_regions.scoresheet must fit inside the selected OCR monitor."
                )
            screenshot = capture.grab(
                {
                    "left": monitor["left"] + capture_region["x"],
                    "top": monitor["top"] + capture_region["y"],
                    "width": capture_region["width"],
                    "height": capture_region["height"],
                }
            )
            frame = np.frombuffer(screenshot.rgb, dtype=np.uint8).reshape(
                screenshot.height, screenshot.width, 3
            )
        return frame

    def _read_name_boxes(
        self, frame: Any, name_boxes: dict[str, dict[str, int]]
    ) -> tuple[list[Any], list[list[tuple[str, float]]]]:
        """Crop and OCR both name boxes from ``frame``.

        Returns the two crops and the OCR readings for each side, so callers
        only need to pick a winner and decide how to encode the crops.
        """
        crops: list[Any] = []
        all_readings: list[list[tuple[str, float]]] = []
        for side in ("left", "right"):
            crop = self._crop_box(frame, name_boxes[side], side)
            all_readings.append(self._read_box(crop))
            crops.append(crop)
        return crops, all_readings

    @staticmethod
    def _crop_box(
        frame: Any, box: dict[str, int], label: str
    ) -> Any:
        left = box["x"]
        top = box["y"]
        crop = frame[top : top + box["height"], left : left + box["width"]]
        if crop.size == 0:
            raise RuntimeError(
                f"OCR {label} box produced an empty image crop. "
                f"Ensure the box ({left},{top} {box['width']}x{box['height']}) "
                f"fits inside capture region ({frame.shape[1]}x{frame.shape[0]})."
            )
        return crop

    def _read_box(self, crop: Any) -> list[tuple[str, float]]:
        reader = self._load_reader()
        return [
            (self.normalize_text(text), float(confidence))
            for _, text, confidence in reader.readtext(
                crop, detail=1, paragraph=False
            )
        ]

    @staticmethod
    def _best_reading(readings: list[tuple[str, float]]) -> tuple[str, float]:
        """Return the highest-confidence OCR reading, or an empty result."""
        if not readings:
            return "", 0.0
        return max(readings, key=lambda reading: reading[1])

    @staticmethod
    def _encode_png(crop: Any) -> bytes:
        """Encode one crop as PNG bytes, or return an empty payload without Pillow."""
        try:
            import io

            from PIL import Image
        except ImportError:
            return b""
        buffer = io.BytesIO()
        Image.fromarray(crop, mode="RGB").save(buffer, format="PNG")
        return buffer.getvalue()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._reset_detection_if_requested()
                settings = self.get_settings()
                mode = settings["control"]["mode"]
                ocr_settings = settings["ocr"]
                if not ocr_settings["enabled"]:
                    self._candidate = None
                    self._candidate_count = 0
                    self._last_emitted = None
                    self._set_status(state="disabled", error=None, matchedBout=None)
                    self._stop.wait(min(1, ocr_settings["interval_seconds"]))
                    continue
                if mode != "automated":
                    self._candidate = None
                    self._candidate_count = 0
                    self._last_emitted = None
                    self._set_status(state="manual", error=None, matchedBout=None)
                    self._stop.wait(min(1, ocr_settings["interval_seconds"]))
                    continue

                if ocr_settings.get("layout_box") is None:
                    self._candidate = None
                    self._candidate_count = 0
                    self._last_emitted = None
                    self._set_status(
                        state="layout-not-calibrated",
                        left="",
                        right="",
                        leftConfidence=None,
                        rightConfidence=None,
                        error=None,
                        matchedBout=None,
                        lastAction=(
                            "OCR matching is paused until the wide-scoreboard "
                            "layout check is calibrated."
                        ),
                    )
                    self._stop.wait(ocr_settings["interval_seconds"])
                    continue

                left, right, layout = self._capture_and_read(settings)
                if (
                    not layout[0]
                    or layout[1] < ocr_settings["minimum_confidence"]
                ):
                    self._candidate = None
                    self._candidate_count = 0
                    self._last_emitted = None
                    self._set_status(
                        state="layout-not-detected",
                        left=left[0],
                        right=right[0],
                        leftConfidence=left[1],
                        rightConfidence=right[1],
                        error=None,
                        matchedBout=None,
                        lastAction=(
                            "The calibrated wide-scoreboard layout was not detected; "
                            "this frame was ignored."
                        ),
                    )
                    self._stop.wait(ocr_settings["interval_seconds"])
                    continue

                if (
                    left[1] < ocr_settings["minimum_confidence"]
                    and right[1] < ocr_settings["minimum_confidence"]
                ):
                    self._candidate = None
                    self._candidate_count = 0
                    self._set_status(
                        state="low-confidence",
                        left=left[0],
                        right=right[0],
                        leftConfidence=left[1],
                        rightConfidence=right[1],
                        error=None,
                        matchedBout=None,
                        lastAction=(
                            "OCR read "
                            f"{left[0] or 'unread'} ({left[1]:.0%}) vs "
                            f"{right[0] or 'unread'} ({right[1]:.0%}); "
                            "both names were below the confidence threshold."
                        ),
                    )
                else:
                    left_name = (
                        left[0]
                        if left[1] >= ocr_settings["minimum_confidence"]
                        else ""
                    )
                    right_name = (
                        right[0]
                        if right[1] >= ocr_settings["minimum_confidence"]
                        else ""
                    )
                    self.observe(
                        left_name,
                        right_name,
                        ocr_settings["stable_readings"],
                    )
                self._stop.wait(ocr_settings["interval_seconds"])
            except Exception as error:
                message = str(error)
                with self._lock:
                    should_log = self._status.get("error") != message
                if should_log:
                    self.logger.exception("OCR scanner is unavailable: %s", error)
                self._set_status(
                    state="error",
                    error=message,
                    lastAction=f"OCR scan failed: {message}",
                )
                self._stop.wait(2)
