"""The Windows app's update feed (.github/windows/appcast.py), written as
windows-app.yml writes it, in a project folder of the test's own."""

import base64
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from Crypto.Signature import eddsa

SCRIPT = Path(__file__).parents[2] / ".github" / "windows" / "appcast.py"
SPARKLE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
# RFC 8032's third test of Ed25519 (section 7.1): a secret key, here the update key's
# seed, its public key, a message, here the .msi's bytes, and the signature they make.
SEED = bytes.fromhex("c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7")
PUBLIC_KEY = bytes.fromhex(
    "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025"
)
MSI = bytes.fromhex("af82")
SIGNATURE = bytes.fromhex(
    "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
    "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"
)
# The public key of the RFC's second test: another key's.
OTHER_PUBLIC_KEY = bytes.fromhex(
    "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"
)
# As GitHub renders a release's notes: a piece of HTML, not all of it ASCII.
NOTES = '<p>Reads <code>.docx</code> files &amp; more… <a href="/pull/1">#1</a></p>\n'
# Sparkle's older format for a key: its 64-byte private key, then its public key.
OLDER_KEY_BYTES = 96
FEED = "appcast-windows.xml"
RELEASE = "https://github.com/example/r3trace/releases/download/v1.2.3"
ED_SIGNATURE = f"{SPARKLE}edSignature"
SIGNED_BY = "signed by the key "


def in_base64(data: bytes) -> str:
    return base64.b64encode(data).decode()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project's folder: its pyproject.toml, which trusts the RFC's public key, the
    .msi of its release and the release's notes."""
    trust(tmp_path, PUBLIC_KEY)
    (tmp_path / "R3Trace.msi").write_bytes(MSI)
    (tmp_path / "notes.html").write_text(NOTES, encoding="utf-8")
    return tmp_path


def trust(project: Path, public_key: bytes) -> None:
    (project / "pyproject.toml").write_text(
        f"""\
[project]
version = "1.2.3"

[project.urls]
Repository = "https://github.com/example/r3trace"

[tool.briefcase.app.r3trace]
formal_name = "R3Trace"

[tool.briefcase.app.r3trace.macOS]
info.SUPublicEDKey = "{in_base64(public_key)}"
""",
        encoding="utf-8",
    )


def write_feed(project: Path, key: bytes = SEED) -> subprocess.CompletedProcess[str]:
    """Write ``project``'s feed with the update key ``key``, as windows-app.yml does."""
    command = [sys.executable, "-I", str(SCRIPT), "R3Trace.msi", "notes.html", FEED]
    return subprocess.run(
        command,
        cwd=project,
        input=f"{in_base64(key)}\n",
        capture_output=True,
        text=True,
        check=False,
    )


def update(project: Path) -> ET.Element:
    """The one update ``project``'s feed offers."""
    (item,) = ET.parse(project / FEED).getroot().findall("channel/item")
    return item


def test_the_feed_offers_the_versions_msi_to_x64_windows_with_no_question_or_restart(
    project: Path,
):
    assert write_feed(project).returncode == 0
    item = update(project)
    (version,) = item.findall(f"{SPARKLE}version")
    (enclosure,) = item.findall("enclosure")
    assert version.text == "1.2.3"
    assert enclosure.attrib | {ED_SIGNATURE: ""} == {
        "url": f"{RELEASE}/R3Trace.msi",
        "length": str(len(MSI)),
        "type": "application/octet-stream",
        f"{SPARKLE}os": "windows-x64",
        ED_SIGNATURE: "",
        f"{SPARKLE}installerArguments": "/passive /norestart",
    }


def test_the_feeds_signature_is_ed25519s_of_the_msis_bytes_by_the_update_key(
    project: Path,
):
    write_feed(project)
    (enclosure,) = update(project).findall("enclosure")
    assert base64.b64decode(enclosure.attrib[ED_SIGNATURE]) == SIGNATURE


def test_the_feed_carries_the_releases_notes_as_the_html_they_are(project: Path):
    write_feed(project)
    (description,) = update(project).findall("description")
    assert description.text == NOTES.strip()


def test_an_update_without_notes_has_no_description(project: Path):
    (project / "notes.html").write_text("", encoding="utf-8")
    assert write_feed(project).returncode == 0
    assert update(project).findall("description") == []


def test_a_key_the_app_does_not_trust_stops_the_feed_before_it_is_written(
    project: Path,
):
    trust(project, OTHER_PUBLIC_KEY)
    written = write_feed(project)
    trusted = in_base64(OTHER_PUBLIC_KEY)
    assert written.returncode != 0
    assert f"the update key is not the one the app trusts, {trusted}" in written.stderr
    assert not (project / FEED).exists()


def test_a_key_in_sparkles_older_format_stops_the_feed_and_says_its_size(
    project: Path,
):
    written = write_feed(project, key=bytes(OLDER_KEY_BYTES))
    assert written.returncode != 0
    assert "the update key is 96 bytes, not a seed's 32" in written.stderr
    assert not (project / FEED).exists()


def test_with_no_key_a_throwaway_one_signs_the_feed_and_the_app_trusts_none_of_it(
    project: Path,
):
    written = write_feed(project, key=b"")
    assert written.returncode == 0
    throwaway = base64.b64decode(written.stdout.strip().rpartition(SIGNED_BY)[2])
    (enclosure,) = update(project).findall("enclosure")
    signature = base64.b64decode(enclosure.attrib[ED_SIGNATURE])
    assert throwaway != PUBLIC_KEY
    # Raises unless the signature is the throwaway key's, of the .msi's bytes.
    eddsa.new(eddsa.import_public_key(throwaway), "rfc8032").verify(MSI, signature)
