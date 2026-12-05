"""Run the actual mirror script against local GitHub fixtures; no network or publication."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).with_name("mirror-release.sh")
TAG = "gitkb-desktop-v2.4.0"
GH = r'''#!/usr/bin/env python3
import hashlib, json, os, shutil, sys
from pathlib import Path
root = Path(os.environ["FIXTURE"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps({"args": args, "source": os.environ["GH_TOKEN"] == "source-token"}) + "\n")
public = root / "public.json"
if args[0] == "api" and "harmony-desktop/releases/tags/" in args[1]:
    print((root / "source.json").read_text())
elif args[:2] == ["release", "download"]:
    for i, arg in enumerate(args):
        # Like gh, a pattern that matches no asset downloads nothing and is not an error.
        if arg == "--pattern" and (root / "assets" / args[i+1]).exists():
            shutil.copyfile(root / "assets" / args[i+1], args[i+1])
elif args[:2] == ["release", "view"]:
    if "tagName" in args:
        if not os.environ.get("LATEST_TAG"): sys.exit("release not found")
        print(json.dumps({"tagName": os.environ["LATEST_TAG"]}))
        sys.exit(0)
    if not public.exists(): sys.exit("release not found")
    print("https://api.github.com/public" if "--jq" in args else json.dumps({"apiUrl": "https://api.github.com/public"}))
elif args[:2] == ["release", "create"]:
    json.dump({"tag_name": args[2], "draft": True, "prerelease": False, "assets": []}, public.open("w"))
elif args[:2] == ["release", "upload"]:
    assert "--clobber" not in args
    release = json.loads(public.read_text())
    paths = [Path(a) for a in args[3:] if Path(a).is_file()]
    for i, path in enumerate(paths):
        assert not any(a["name"] == path.name for a in release["assets"])
        release["assets"].append({"name": path.name, "digest": "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()})
        json.dump(release, public.open("w"))
        if os.environ.get("FAIL_UPLOAD") and i == 1: sys.exit("interrupted upload")
elif args[:2] == ["release", "edit"]:
    release = json.loads(public.read_text())
    release["draft"] = False
    json.dump(release, public.open("w"))
elif args[:3] == ["api", "--method", "DELETE"]:
    release = json.loads(public.read_text())
    release["assets"] = [a for a in release["assets"] if a.get("id") != int(args[3].rsplit("/",1)[1])]
    json.dump(release, public.open("w"))
elif args[0] == "api": print(public.read_text())
else: sys.exit("unexpected gh " + repr(args))
'''


class MirrorRelease(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()
        (self.root / "gh").write_text(GH)
        (self.root / "gh").chmod(0o755)
        self.signature = "fixture-minisign-signature"
        url = f"https://github.com/gitkb/gitkb-desktop-releases/releases/download/{TAG}/GitKB_universal.app.tar.gz"
        self.manifest = {"version": "2.4.0", "platforms": {
            platform: {"url": url, "signature": self.signature}
            for platform in ("darwin-aarch64", "darwin-x86_64")}}
        for name in ["GitKB_universal.dmg", "GitKB_universal.app.tar.gz", "GitKB_operator-adapters_universal-apple-darwin.tar.gz"]:
            (self.assets / name).write_text(name)
        for name in ["GitKB_universal.dmg", "GitKB_operator-adapters_universal-apple-darwin.tar.gz"]:
            digest = hashlib.sha256((self.assets / name).read_bytes()).hexdigest()
            (self.assets / (name + ".sha256")).write_text(f"{digest}  {name}\n")
        (self.assets / "checksums.txt").write_text("".join(
            p.read_text() for p in sorted(self.assets.glob("*.sha256"))))
        (self.assets / "GitKB_universal.app.tar.gz.sig").write_text(self.signature + "\n")
        self.write_manifest()

    def write_manifest(self):
        (self.assets / "latest.json").write_text(json.dumps(self.manifest))
        self.source = {"tag_name": TAG, "draft": False, "prerelease": False,
                       "published_at": "2026-12-01T00:00:00Z", "body": "Release notes", "assets": [
                           {"name": p.name, "digest": "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()}
                           for p in sorted(self.assets.iterdir())]}
        self.write_source()

    def write_source(self):
        (self.root / "source.json").write_text(json.dumps(self.source))

    def run_mirror(self, **extra):
        env = dict(os.environ, PATH=f"{self.root}{os.pathsep}{os.environ['PATH']}", FIXTURE=str(self.root),
                   TAG=TAG, RUNNER_TEMP=str(self.root), GH_TOKEN="public-token",
                   DESKTOP_SOURCE_TOKEN="source-token", GITHUB_REPOSITORY="gitkb/gitkb-desktop-releases")
        return subprocess.run(["bash", str(SCRIPT)], env=env | extra, capture_output=True, text=True, timeout=30)

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def test_complete_publication_and_identical_retry(self):
        result = self.run_mirror()
        self.assertEqual(result.returncode, 0, result.stderr)
        public = json.loads((self.root / "public.json").read_text())
        self.assertFalse(public["draft"])
        self.assertEqual({a["name"]: a["digest"] for a in public["assets"]},
                         {a["name"]: a["digest"] for a in self.source["assets"]})
        calls = self.calls()
        self.assertTrue(calls[0]["source"])
        self.assertTrue(calls[1]["source"])
        self.assertTrue(all(not c["source"] for c in calls[2:]))
        upload = next(c["args"] for c in calls if c["args"][:2] == ["release", "upload"])
        self.assertEqual(upload[-1], "latest.json")
        before = (self.root / "public.json").read_bytes()
        count = len(calls)
        result = self.run_mirror()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(before, (self.root / "public.json").read_bytes())
        self.assertFalse(any(c["args"][:2] in (["release", "upload"], ["release", "edit"])
                             for c in self.calls()[count:]))

    def test_latest_selection_uses_numeric_versions_without_blocking_older_releases(self):
        for latest, expected in [("gitkb-desktop-v2.3.9", "true"),
                                 (TAG, "true"), ("gitkb-desktop-v2.4.1", "false"),
                                 ("gitkb-desktop-v2.10.0", "false")]:
            with self.subTest(latest=latest):
                (self.root / "public.json").unlink(missing_ok=True)
                result = self.run_mirror(LATEST_TAG=latest)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(json.loads((self.root / "public.json").read_text())["draft"])
                publish = next(c["args"] for c in reversed(self.calls())
                               if c["args"][:2] == ["release", "edit"])
                self.assertIn("--latest=" + expected, publish)
        workflow = SCRIPT.parent.parent / ".github/workflows/on-child-release.yml"
        self.assertIn("group: desktop-mirror\n", workflow.read_text())

    def test_missing_or_tampered_asset_never_creates_public_release(self):
        archive = self.assets / "GitKB_universal.app.tar.gz"
        for missing in [False, True]:
            with self.subTest(missing=missing):
                if missing: archive.unlink()
                else: archive.write_text("tampered")
                result = self.run_mirror()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("GitKB_universal.app.tar.gz", result.stderr)
                self.assertFalse((self.root / "public.json").exists())

    def test_unpublished_or_prerelease_source_is_refused(self):
        for field in ["draft", "prerelease"]:
            with self.subTest(field=field):
                self.source[field] = True
                self.write_source()
                self.assertNotEqual(self.run_mirror().returncode, 0)
                self.assertFalse((self.root / "public.json").exists())
                self.source[field] = False

    def test_invalid_tag_is_refused_before_github_access(self):
        for tag in ["main", "v2.4.0", TAG + "-beta.1"]:
            with self.subTest(tag=tag):
                self.assertNotEqual(self.run_mirror(TAG=tag).returncode, 0)
                self.assertFalse((self.root / "calls.jsonl").exists())

    def test_invalid_manifest_never_creates_public_release(self):
        original = json.dumps(self.manifest)
        for field in ["version", "signature", "url", "platform"]:
            with self.subTest(field=field):
                self.manifest = json.loads(original)
                if field == "version": self.manifest["version"] = "2.3.0"
                elif field == "platform": del self.manifest["platforms"]["darwin-aarch64"]
                else: self.manifest["platforms"]["darwin-aarch64"][field] = "wrong"
                self.write_manifest()
                self.assertNotEqual(self.run_mirror().returncode, 0)
                self.assertFalse((self.root / "public.json").exists())

    def test_partial_draft_retry_does_not_replace_assets(self):
        self.assertNotEqual(self.run_mirror(FAIL_UPLOAD="1").returncode, 0)
        partial = json.loads((self.root / "public.json").read_text())
        self.assertTrue(partial["draft"])
        self.assertEqual(len(partial["assets"]), 2)
        result = self.run_mirror()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads((self.root / "public.json").read_text())["draft"])

    def test_published_asset_mismatch_is_never_overwritten(self):
        self.assertEqual(self.run_mirror().returncode, 0)
        public = json.loads((self.root / "public.json").read_text())
        public["assets"][0]["digest"] = "sha256:tampered"
        (self.root / "public.json").write_text(json.dumps(public))
        before = (self.root / "public.json").read_bytes()
        self.assertNotEqual(self.run_mirror().returncode, 0)
        self.assertEqual(before, (self.root / "public.json").read_bytes())

    def test_empty_starter_can_only_be_repaired_in_draft(self):
        for draft in [False, True]:
            with self.subTest(draft=draft):
                public = dict(self.source, draft=draft, assets=[{
                    "id": 123, "name": "GitKB_universal.dmg", "state": "starter", "size": 0}])
                (self.root / "public.json").write_text(json.dumps(public))
                result = self.run_mirror()
                self.assertEqual(result.returncode == 0, draft, result.stderr)


if __name__ == "__main__":
    unittest.main()
