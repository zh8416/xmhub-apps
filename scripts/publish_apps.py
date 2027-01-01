#!/usr/bin/env python3
"""Publish selected plugins from a source directory of the multi-app repository.

Reuses the pinned Hub SDK packer for deterministic bundle-v1 packages, then
merges every offered package into the target catalog branch. Stable and test
sources are separated by --apps-dir / --catalog-branch / --key.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile


def run(*args, cwd=None, capture=True):
    if capture:
        return subprocess.check_output(args, cwd=cwd, text=True, encoding="utf-8").strip()
    subprocess.check_call(args, cwd=cwd)
    return ""


def write_json(path: Path, value: dict) -> None:
    path.write_bytes((json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def release_exists(tag: str, repo: str) -> bool:
    query = subprocess.run(
        ["gh", "release", "view", tag, "-R", repo, "--json", "tagName"],
        capture_output=True, text=True, encoding="utf-8",
    )
    return query.returncode == 0


def ensure_release_asset(asset: Path, tag: str, repo: str, title: str, notes: str) -> None:
    query = subprocess.run(
        ["gh", "release", "view", tag, "-R", repo, "--json", "assets,isDraft"],
        capture_output=True, text=True, encoding="utf-8",
    )
    existing = None
    if query.returncode == 0:
        existing = json.loads(query.stdout)
    elif "release not found" not in query.stderr.lower():
        raise RuntimeError(query.stderr.strip())

    if existing is None:
        run("gh", "release", "create", tag, str(asset), "-R", repo,
            "--title", title, "--notes", notes, "--latest=false")
        return

    names = [a["name"] for a in existing["assets"]]
    if names and names != [asset.name]:
        raise RuntimeError(f"Unexpected assets in release {tag}: {names}")
    if not names:
        run("gh", "release", "upload", tag, str(asset), "-R", repo, "--clobber")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            run("gh", "release", "download", tag, "-R", repo, "--dir", tmp)
            downloaded = Path(tmp) / asset.name
            if not downloaded.is_file() or downloaded.read_bytes() != asset.read_bytes():
                run("gh", "release", "delete-asset", tag, asset.name, "-R", repo, "--yes")
                run("gh", "release", "upload", tag, str(asset), "-R", repo)
    if existing["isDraft"]:
        run("gh", "release", "edit", tag, "-R", repo, "--draft=false", "--latest=false")


def resign_asset(source: Path, target: Path, key: Path, signing) -> None:
    """Re-sign an existing .mihub package with the repository source key."""
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        with zipfile.ZipFile(source) as envelope:
            names = set(envelope.namelist())
            if not {"package.zip", "package.sig"}.issubset(names):
                raise RuntimeError(f"Invalid .mihub envelope: {source.name}")
            bundle = work / "package.zip"
            bundle.write_bytes(envelope.read("package.zip"))
        signer = work / "signer.pem"
        signature = work / "package.sig"
        signing.ensure_signing_key(key, signer)
        signing.require_p256_public_key(signer)
        signing.sign_detached(bundle, key, signature)
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as envelope:
            envelope.write(bundle, "package.zip")
            envelope.write(signature, "package.sig")
            envelope.write(signer, "signer.pem")


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", required=True, help="Path to pinned xiaomi-nas-plugin-hub checkout")
    parser.add_argument("--key", required=True, help="Path to source private signing key")
    parser.add_argument("--apps", default="", help="Comma-separated app ids under --apps-dir")
    parser.add_argument("--apps-dir", default="apps", help="Source directory containing plugin folders")
    parser.add_argument("--catalog-branch", default="catalog", help="Target catalog branch")
    parser.add_argument("--remove", default="", help="Comma-separated plugin ids to drop from the target catalog")
    parser.add_argument("--resign", action="store_true", help="Re-sign existing Release assets with the new source key")
    parser.add_argument("--source-name", "--name", dest="source_name", default="zh8416 社区插件", help="Catalog name")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", "zh8416/xmhub-apps"))
    args = parser.parse_args()
    apps_dir = args.apps_dir.strip("/")
    catalog_branch = args.catalog_branch.strip("/")
    if not apps_dir or not catalog_branch or ".." in apps_dir or ".." in catalog_branch:
        raise RuntimeError("Invalid --apps-dir or --catalog-branch")
    source_root = root / apps_dir
    if not source_root.is_dir():
        raise RuntimeError(f"Missing source directory: {source_root}")

    tools = Path(args.tools).resolve()
    sys.path.insert(0, str(tools))
    from hub import manifest as hub_manifest, signing
    from plugin_sdk import cli as sdk_cli
    from scripts.prepare_catalog_branch import entry_from_asset

    key = Path(args.key).resolve()
    public = key.parent / "source-public.pem"
    fingerprint = signing.ensure_signing_key(key, public)
    signing.require_p256_public_key(public)
    print("Source key fingerprint:", fingerprint)

    assets = []
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        out = work / "assets"
        out.mkdir()
        for app_id in [x.strip() for x in args.apps.split(",") if x.strip()]:
            project = source_root / app_id
            meta = json.loads((project / "plugin.json").read_text(encoding="utf-8"))
            if meta["id"] != app_id:
                raise RuntimeError(f"plugin.json id mismatch in {apps_dir}/{app_id}")
            pid, version = meta["id"], meta["version"]
            tag = f"plugin-{pid}-v{version}"
            asset = out / f"{pid}-{version}.mihub"
            if args.resign and release_exists(tag, args.repo):
                with tempfile.TemporaryDirectory() as dl:
                    run("gh", "release", "download", tag, "-R", args.repo, "--dir", dl)
                    original = Path(dl) / asset.name
                    if not original.is_file():
                        raise RuntimeError(f"Missing existing release asset: {tag}/{asset.name}")
                    resign_asset(original, asset, key, signing)
                ensure_release_asset(asset, tag, args.repo, f"{meta['name']} {version}",
                                     f"[{meta['name']}](https://github.com/{args.repo}/tree/main/{apps_dir}/{app_id})")
            else:
                sdk_cli.pack(project, out, key)
                commit = os.environ.get("GITHUB_SHA") or run("git", "rev-parse", "HEAD", cwd=root)
                existing_tag = run("git", "ls-remote", "--refs", f"https://github.com/{args.repo}.git", f"refs/tags/{tag}")
                if existing_tag and existing_tag.split()[0] != commit:
                    raise RuntimeError(f"Tag {tag} belongs to another commit")
                if not existing_tag:
                    run("git", "push", f"https://github.com/{args.repo}.git", f"{commit}:refs/tags/{tag}", cwd=root)
                ensure_release_asset(asset, tag, args.repo, f"{meta['name']} {version}",
                                     f"[{meta['name']}](https://github.com/{args.repo}/tree/main/{apps_dir}/{app_id})")
            entry, icon = entry_from_asset(asset, tag, public, None, external=True)
            assets.append((entry, icon, asset))
            print("Prepared", entry["id"], entry["version"], tag)

        checkout = work / "catalog"
        run("git", "init", "--quiet", str(checkout))
        remote = f"https://github.com/{args.repo}.git"
        run("git", "remote", "add", "origin", remote, cwd=checkout)
        old_packages = []
        if run("git", "ls-remote", "--refs", remote, f"refs/heads/{catalog_branch}"):
            run("git", "fetch", "--quiet", "--depth=1", "origin", f"refs/heads/{catalog_branch}", cwd=checkout)
            run("git", "checkout", "--quiet", "--detach", "FETCH_HEAD", cwd=checkout)
            old_catalog = checkout / "catalog.json"
            if old_catalog.is_file():
                old_packages = json.loads(old_catalog.read_text(encoding="utf-8")).get("packages", [])
                (checkout / "catalog.json").unlink()
                (checkout / "catalog.json.sig").unlink(missing_ok=True)
                (checkout / "source-public.pem").unlink(missing_ok=True)

        merged = {}
        for pkg in old_packages:
            merged[pkg["id"]] = pkg
        for rid in [x.strip() for x in args.remove.split(",") if x.strip()]:
            merged.pop(rid, None)
        for entry, icon, asset in assets:
            merged[entry["id"]] = entry
            (checkout / "icons").mkdir(exist_ok=True)
            (checkout / "icons" / f"{entry['id']}.png").write_bytes(icon)
            (checkout / "bundles").mkdir(exist_ok=True)
            bundle_name = Path(entry["bundle"]).name
            sig_name = Path(entry["signature"]).name
            with zipfile.ZipFile(asset) as envelope:
                (checkout / "bundles" / bundle_name).write_bytes(envelope.read("package.zip"))
                (checkout / "bundles" / sig_name).write_bytes(envelope.read("package.sig"))

        packages = [merged[k] for k in sorted(merged)]
        catalog = hub_manifest.catalog_document(packages, int(time.time()))
        catalog["name"] = args.source_name
        write_json(checkout / "catalog.json", catalog)
        signing.sign_detached(checkout / "catalog.json", key, checkout / "catalog.json.sig")
        (checkout / "source-public.pem").write_bytes(public.read_bytes())
        hub_manifest.load_verified_catalog(checkout, public)
        for entry, _, _ in assets:
            bundle = checkout / entry["bundle"]
            signature = checkout / entry["signature"]
            signing.verify_detached(bundle, signature, public)

        run("git", "add", "-A", cwd=checkout)
        if run("git", "status", "--porcelain", cwd=checkout):
            summary = ", ".join(e["id"] + "-" + e["version"] for e, _, _ in assets)
            if summary:
                message = "Publish " + summary
            else:
                message = "Update catalog: " + (", ".join(args.remove.split(",")) or "metadata")
            run("git", "-c", "user.name=Plugin releases",
                "-c", "user.email=release@users.noreply.github.com",
                "commit", "--quiet", "-m", message, cwd=checkout)
            run("git", "push", "origin", f"HEAD:refs/heads/{catalog_branch}", cwd=checkout)
        print("Catalog published:", ", ".join(e["id"] + " " + e["version"] for e in packages))


if __name__ == "__main__":
    main()
