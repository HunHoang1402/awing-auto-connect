import sys

from app import __version__, about


def test_about_details_vscode_style_rows():
    keys = [k for k, _ in about.get_about_details()]
    assert keys == ["Version", "Build", "Date", "Edge", "WebView2", "Selenium", "pywebview", "Python", "OS"]
    text = about.format_about_text()
    assert f"Version: {__version__} (" in text and "OS: " in text


def test_about_marks_packaged_build(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(about, "BUILD_ID", "abc123def456")
    monkeypatch.setattr(about, "BUILD_DATE", "2026-12-12T22:50:00+07:00")
    d = dict(about.get_about_details())
    assert d["Version"].endswith("(user setup)")
    assert d["Build"] == "abc123def456" and d["Date"].startswith("2026-12-12")


def test_os_line_matches_vscode_format(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(about.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(about.platform, "version", lambda: "10.0.26300")
    assert about._os_details() == "Windows_NT x64 10.0.26300"
