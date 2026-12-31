#!/usr/bin/env python3
"""Generate and validate the Scoop manifests for the filesystem and disk image CLIs."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys

BUCKET = Path(__file__).resolve().parents[1] / "bucket"
FILESYSTEMS = ("bcachefs", "btrfs", "erofs", "exfat", "ext4", "fat", "ntfs", "squashfs", "xfs")
IMAGES = ("qcow2", "vhd", "vhdx", "vmdk")
# Repository name -> the tool it installs and what the manifest calls it.
TOOLS = {
    **{
        f"rust-fs-{name}": (f"fs.{name}", f"Command-line tools for the {name.upper()} filesystem")
        for name in FILESYSTEMS
    },
    **{
        f"rust-img-{name}": (f"img.{name}", f"Command-line tool for {name.upper()} disk images")
        for name in IMAGES
    },
}
# Repositories whose release archives are named for their crate, not the repository.
ARCHIVE_NAMES = {"rust-fs-fat": "rust-fs-fat32"}
ARCHITECTURES = {"64bit": "x86_64", "arm64": "arm64"}


def release(repo, tag=None):
    endpoint = f"repos/{repo}/releases"
    if tag is not None:
        endpoint += f"/tags/{tag}"
    # This includes stable releases even when a repository's latest release
    # predates its first Windows build. Exclude draft and pre-release builds.
    result = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", endpoint],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
    )
    pages = json.loads(result.stdout)
    if tag is not None:
        return pages[0]
    return [
        item for page in pages for item in page
        if not item["draft"] and not item["prerelease"]
    ]


def manifest(name, published):
    if published["draft"] or published["prerelease"]:
        raise ValueError(f"{published['tag_name']} is not a stable release")
    match = re.fullmatch(r"v(\d+\.\d+\.\d+)", published["tag_name"])
    if match is None:
        return None
    version = match[1]
    tool, description = TOOLS[name]
    archive = ARCHIVE_NAMES.get(name, name)
    homepage = f"https://github.com/antimatter-studios/{name}"
    base = f"{homepage}/releases/download"
    assets = {asset["name"]: asset for asset in published["assets"]}
    names = {
        architecture: f"{archive}-{version}-windows-{target}.zip"
        for architecture, target in ARCHITECTURES.items()
    }
    if not any(filename in assets for filename in names.values()):
        return None

    architectures = {}
    for architecture, filename in names.items():
        url = f"{base}/v{version}/{filename}"
        asset = assets.get(filename)
        if asset is None or asset.get("browser_download_url") != url or asset.get("state") != "uploaded":
            raise ValueError(f"{name} v{version} is missing {filename}")
        digest = asset.get("digest") or ""
        if re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
            raise ValueError(f"{filename} has no published SHA-256 digest")
        architectures[architecture] = {"url": url, "hash": digest.removeprefix("sha256:")}

    return {
        "version": version,
        "description": description,
        "homepage": homepage,
        "license": "MIT OR Apache-2.0" if name == "rust-fs-ntfs" else "MIT",
        "architecture": architectures,
        "bin": f"bin/{tool}.exe",
        "checkver": {"github": homepage},
        "autoupdate": {
            "architecture": {
                architecture: {
                    "url": f"{base}/v$version/{archive}-$version-windows-{target}.zip",
                }
                for architecture, target in ARCHITECTURES.items()
            },
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "update"))
    args = parser.parse_args()
    if args.mode == "check":
        paths = sorted(BUCKET.glob("rust-*.json"))
        if not paths:
            raise ValueError("no driver manifests found")
        for path in paths:
            if path.stem not in TOOLS:
                raise ValueError(f"{path.name} is not in the driver registry")
            actual = json.loads(path.read_text(encoding="utf-8"))
            version = actual.get("version")
            if not isinstance(version, str) or re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
                raise ValueError(f"{path.name} has an invalid version")
            expected = manifest(path.stem, release(f"antimatter-studios/{path.stem}", f"v{version}"))
            if actual != expected:
                raise ValueError(f"{path.name} differs from its release manifest")
            print(f"{path.name} matches the template and release assets")
        return

    # Resolve all releases before writing so an API or asset failure leaves
    # the previous set of manifests intact.
    updates = {}
    for name in TOOLS:
        published = release(f"antimatter-studios/{name}")
        for item in published:
            expected = manifest(name, item)
            if expected is not None:
                updates[BUCKET / f"{name}.json"] = expected
                break
    for path, data in updates.items():
        path.write_text(json.dumps(data, indent=4) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"driver manifests: {error}")
