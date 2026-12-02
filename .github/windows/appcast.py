"""Write the Windows app's update feed, which its WinSparkle reads
(r3trace.app.winsparkle's FEED), for .github/workflows/windows-app.yml:

    python .github/windows/appcast.py MSI NOTES FEED < KEY

from the project's folder, whose pyproject.toml gives the version, the repository
whose release serves MSI, by its name, under the tag v<version>, and the key the app
trusts: the Mac app's SUPublicEDKey, which a test holds r3trace.app.winsparkle's
PUBLIC_KEY to. NOTES holds the release's notes as HTML, which WinSparkle shows, or
nothing for an update without notes. KEY is the update key, SPARKLE_PRIVATE_KEY's
value, which must be the base64 of its Ed25519 seed, as Sparkle's generate_keys
exports a key it made, and not the 96 bytes of Sparkle's older format; with none, a
throwaway key signs, as in a run that isn't signed.

The feed's one update is MSI, for x64 Windows, run with ``INSTALLER_ARGUMENTS`` and
signed over its bytes as Sparkle's sign_update signs. Before FEED is written, the
signature is checked as WinSparkle checks it, with the key the app trusts, or the
throwaway's own. Nothing of r3trace's is imported: the job that runs this holds the
update key.
"""

import base64
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

SPARKLE = "http://www.andymatuschak.org/xml-namespaces/sparkle"
CURVE = "Ed25519"
SEED_BYTES = 32
# RFC 8032's plain Ed25519, which Sparkle and WinSparkle sign and verify with.
MODE = "rfc8032"
# WinSparkle's name for a download that only its x64 DLL, the app's, takes.
OS = "windows-x64"
# msiexec's: a progress bar and no question, and no restart of the computer, which
# /passive alone makes without asking whenever the installer finds one necessary.
INSTALLER_ARGUMENTS = "/passive /norestart"


def update_key(secret: str, trusted: str) -> tuple[ECC.EccKey, str]:
    """The key that signs the update, and the public key, in base64, its signature
    must verify with: for ``secret``, SPARKLE_PRIVATE_KEY's value, that key and
    ``trusted``, the app's; for none, a throwaway key and its own public key."""
    if not secret:
        key = ECC.generate(curve=CURVE)
        return key, base64.b64encode(key.public_key().export_key(format="raw")).decode()
    seed = base64.b64decode(secret, validate=True)
    if len(seed) != SEED_BYTES:
        sys.exit(f"the update key is {len(seed)} bytes, not a seed's {SEED_BYTES}")
    return ECC.construct(curve=CURVE, seed=seed), trusted


def signature(data: bytes, key: ECC.EccKey, public: str) -> str:
    """``key``'s signature of ``data``, in base64, which must verify with ``public``."""
    signed = eddsa.new(key, MODE).sign(data)
    verifier = eddsa.new(eddsa.import_public_key(base64.b64decode(public)), MODE)
    try:
        verifier.verify(data, signed)
    except ValueError:
        sys.exit(f"the update key is not the one the app trusts, {public}")
    return base64.b64encode(signed).decode()


def main(msi: Path, notes: Path, feed: Path) -> None:
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    app = project["tool"]["briefcase"]["app"]["r3trace"]
    version = project["project"]["version"]
    repository = project["project"]["urls"]["Repository"]
    url = f"{repository}/releases/download/v{version}/{msi.name}"
    trusted = app["macOS"]["info"]["SUPublicEDKey"]
    key, public = update_key(sys.stdin.read().strip(), trusted)
    data = msi.read_bytes()
    enclosure = {
        "url": url,
        "length": str(len(data)),
        "type": "application/octet-stream",
        ET.QName(SPARKLE, "os"): OS,
        ET.QName(SPARKLE, "edSignature"): signature(data, key, public),
        ET.QName(SPARKLE, "installerArguments"): INSTALLER_ARGUMENTS,
    }
    ET.register_namespace("sparkle", SPARKLE)
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = app["formal_name"]
    item = ET.SubElement(channel, "item")
    ET.SubElement(item, "title").text = version
    ET.SubElement(item, ET.QName(SPARKLE, "version")).text = version
    html = notes.read_text(encoding="utf-8").strip()
    if html:
        ET.SubElement(item, "description").text = html
    ET.SubElement(item, "enclosure", enclosure)
    ET.indent(rss)
    ET.ElementTree(rss).write(feed, encoding="utf-8", xml_declaration=True)
    print(f"{feed}: {version} at {url}, signed by the key {public}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
