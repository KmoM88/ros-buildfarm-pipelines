"""Hermetic unit tests for console section timing and package version parsing."""

from textwrap import dedent

import pytest

from buildfarm_tools.core import SectionTiming, extract_package_version, parse_console_sections


def test_parse_iso8601_sections_and_package_version() -> None:
    console = dedent(
        """\
        [2026-11-18T19:00:01.250Z] # BEGIN SECTION: Build Dockerfile - binarydeb task
        [2026-11-18T19:00:11.500Z] Step 1/8 : FROM ubuntu:resolute
        [2026-11-18T19:00:16.750Z] # END SECTION
        [2026-11-18 19:00:17.000] # BEGIN SECTION: Run Dockerfile - binarydeb task
        [2026-11-18 19:00:20.000] # BEGIN SUBSECTION: get sourcedeb
        [2026-11-18 19:00:22.000] # END SUBSECTION
        [2026-11-18 19:00:25.500] # END SECTION
        2026-11-18T19:00:26.000Z # BEGIN SECTION: Build Dockerfile - build binarydeb
        2026-11-18T19:00:50.250Z # END SECTION
        [2026-11-18T19:00:51.000Z] # BEGIN SECTION: Run Dockerfile - build binarydeb
        [2026-11-18T19:02:51.000Z] Package 'ros-lyrical-rclcpp' version: 32.0.4-1resolute.20261118.220000
        [2026-11-18T19:02:53.500Z] # END SECTION
        """
    )
    sections = parse_console_sections(console)
    assert sections == (
        SectionTiming("Build Dockerfile - binarydeb task", pytest.approx(15.5)),
        SectionTiming("Run Dockerfile - binarydeb task", pytest.approx(8.5)),
        SectionTiming("Build Dockerfile - build binarydeb", pytest.approx(24.25)),
        SectionTiming("Run Dockerfile - build binarydeb", pytest.approx(122.5)),
    )
    assert extract_package_version(console) == "32.0.4-1resolute.20261118.220000"


def test_parse_hms_midnight_rollover_ansi_and_missing_version() -> None:
    console = dedent(
        """\
        \x1b[32m23:59:50.250 # BEGIN SECTION: Build Dockerfile - binarydeb task\x1b[0m
        23:59:59.000 building image...
        00:00:02.000 still building across midnight...
        [00:00:15.750] # END SECTION
        00:00:16.000 # BEGIN SECTION: Run Dockerfile - build binarydeb
        00:01:46.500 # END SECTION
        # BEGIN SECTION: Unclosed trailing section
        """
    )
    sections = parse_console_sections(console)
    assert sections == (
        SectionTiming("Build Dockerfile - binarydeb task", pytest.approx(25.5)),
        SectionTiming("Run Dockerfile - build binarydeb", pytest.approx(90.5)),
    )
    assert extract_package_version(console) is None
    assert parse_console_sections("") == ()
