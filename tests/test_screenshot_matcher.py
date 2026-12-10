"""
Unit tests for screenshot matcher name conversion
and duplicate screenshot detection.
"""

import pytest

from app.screenshot_matcher import (
    patient_name_to_claimant_folder,
    split_duplicate_screenshot_matches,
)

@pytest.mark.parametrize(
    "patient_name, expected",
    [
        ("John Smith", "smithjohn"),
        ("John Michael Smith", "smithjohn"),
        ("John Michael David Smith", "smithjohn"),
        ("Smith, John Michael", "smithjohn"),
        (None, ""),
        ("", ""),
        ("John", ""),
        (", John", ""),
    ],
)
def test_patient_name_to_claimant_folder(patient_name, expected):
    assert patient_name_to_claimant_folder(patient_name) == expected


def make_match(case_id, screenshot_path):
    return {
        "row": {"Case ID": case_id},
        "screenshot_path": screenshot_path,
    }


def test_no_duplicate_screenshots():
    matches = [
        make_match("1001", "/screenshots/one.png"),
        make_match("1002", "/screenshots/two.png"),
    ]

    safe, skipped = split_duplicate_screenshot_matches(matches)

    assert safe == matches
    assert skipped == []


def test_two_cases_sharing_screenshot():
    matches = [
        make_match("1001", "/screenshots/one.png"),
        make_match("1002", "/screenshots/one.png"),
    ]

    safe, skipped = split_duplicate_screenshot_matches(matches)

    assert safe == []
    assert skipped == matches


def test_screenshot_paths_case_insensitive():
    matches = [
        make_match("1001", "/Screenshots/One.PNG"),
        make_match("1002", "/screenshots/one.png"),
    ]

    safe, skipped = split_duplicate_screenshot_matches(matches)

    assert safe == []
    assert skipped == matches


def test_three_cases_sharing_screenshot():
    matches = [
        make_match("1001", "/screenshots/one.png"),
        make_match("1002", "/screenshots/one.png"),
        make_match("1003", "/screenshots/one.png"),
    ]

    safe, skipped = split_duplicate_screenshot_matches(matches)

    assert safe == []
    assert skipped == matches


def test_input_list_is_not_modified():
    matches = [
        make_match("1001", "/screenshots/one.png"),
        make_match("1002", "/screenshots/one.png"),
        make_match("1003", "/screenshots/two.png"),
    ]

    original = list(matches)

    safe, skipped = split_duplicate_screenshot_matches(matches)

    assert matches == original
    assert [m["row"]["Case ID"] for m in safe] == ["1003"]
    assert [m["row"]["Case ID"] for m in skipped] == ["1001", "1002"]



@pytest.mark.parametrize(
    "configured_value, expected_seconds",
    [
        (30, 1800),
        (0, 900),
        (0.5, 900),
        (None, 900),
    ],
)
def test_screenshot_matcher_uses_configured_lock_timeout(
    monkeypatch, configured_value, expected_seconds
):
    """Live screenshot matching uses the validated shared lock timeout."""
    from datetime import datetime
    from app import screenshot_matcher

    class FakeWorksheet:
        def get_all_records(self):
            return []

    class FakeSpreadsheet:
        def worksheet(self, name):
            return FakeWorksheet()

    class FakeClient:
        def open_by_key(self, key):
            return FakeSpreadsheet()

    monkeypatch.setattr(
        screenshot_matcher, "SHEET_ID", "test-sheet"
    )
    monkeypatch.setattr(
        screenshot_matcher,
        "get_dropbox_client",
        lambda: object(),
    )
    monkeypatch.setattr(
        screenshot_matcher.gspread,
        "service_account",
        lambda **kwargs: FakeClient(),
    )
    monkeypatch.setattr(
        screenshot_matcher,
        "load_config",
        lambda: {
            "sweep_lock_stale_minutes": configured_value
        },
    )

    fake_match = {
        "row": {
            "Case ID": "100",
            "Patient Name": "Test Patient",
        },
        "provider": "Test Provider",
        "screenshot_path": "/test/screenshot.png",
        "upload_time": datetime(2026, 12, 9, 10, 0),
    }

    monkeypatch.setattr(
        screenshot_matcher,
        "split_duplicate_screenshot_matches",
        lambda matches: ([fake_match], []),
    )

    received = []

    class StopBeforeMovement(Exception):
        pass

    def fake_acquire(filename, mode, stale_seconds):
        received.append((filename, mode, stale_seconds))
        raise StopBeforeMovement()

    monkeypatch.setattr(
        screenshot_matcher, "acquire", fake_acquire
    )

    with pytest.raises(StopBeforeMovement):
        screenshot_matcher.move_matches(dry_run=False)

    assert received == [
        (
            "pricing.lock",
            "screenshot-matcher-live",
            expected_seconds,
        )
    ]
