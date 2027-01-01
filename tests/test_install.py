"""Installation checks use a tiny synthetic file and no network."""

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import assets
from lecturedub_zh.common import DubError


class Installer(unittest.TestCase):
    def test_speaker_model_is_shared_by_all_installers_and_offline_evaluation(self):
        from scripts.windows import entries
        from lecturedub_zh.offline import MODEL_GROUPS

        evaluation = assets.selected_assets({"evaluation"})
        model = next(e for e in evaluation if e["path"] == "models/eval/campplus.onnx")
        self.assertIn(model["group"], MODEL_GROUPS)
        for profile in (
            entries(),
            assets.selected_assets({"models", "cpu"}),
            assets.selected_assets({"models", "cuda"}),
            assets.selected_assets({"models", "evaluation"}),
        ):
            installed = [e for e in profile if e["path"] == model["path"]]
            self.assertEqual(installed, [dict(model, group="models")])
        self.assertEqual(assets.selected_assets({"evaluation"}), evaluation)

    def test_missing_subtitle_dependency_is_reported_before_an_expensive_dub(self):
        from lecturedub_zh import cli

        args = cli.parser().parse_args([__file__])
        with (
            patch.object(cli.importlib.util, "find_spec", return_value=None),
            patch.object(cli, "source_info") as probe,
            self.assertRaisesRegex(DubError, "rjieba"),
        ):
            cli.finalize_config(args)
        probe.assert_not_called()

    def test_linux_profiles_pin_exactly_one_runtime(self):
        self.assertEqual({e["group"] for e in assets.selected_assets({"cpu"})}, {"cpu"})
        for backend in ("cpu", "cuda"):
            selected = assets.selected_assets({"tools", backend, "models"})
            self.assertEqual(len(selected), len({item["path"] for item in selected}))
            extra = {
                Path(e["path"]).name
                for e in selected
                if e["group"] == "models" and e["path"].startswith("models/sensevoice/")
            }
            self.assertEqual(
                extra, {"model.int8.onnx", "tokens.txt"} if backend == "cpu" else set()
            )
            archives = [item for item in selected if item["path"].startswith("vendor/audio-v")]
            self.assertEqual(len(archives), 1)
            self.assertIn("-" + backend, archives[0]["path"])
            wheels = [Path(e["path"]).name for e in selected if e["path"].endswith(".whl")]
            for package in ("torch-", "torchaudio-"):
                names = [n for n in wheels if n.startswith(package)]
                self.assertEqual(len(names), 1)
                self.assertEqual("+cpu" in names[0], backend == "cpu")
            if backend == "cpu":
                self.assertFalse(any("nvidia" in n for n in wheels))
                self.assertTrue(all(e["group"] != "cuda" for e in selected))

    def test_distribution_excludes_debug_symbols_and_build_paths(self):
        from desktop.build import check_distribution

        with tempfile.TemporaryDirectory() as folder:
            payload = Path(folder).resolve() / "payload"
            payload.mkdir()
            dll, pdb = payload / "LectureDub.dll", payload / "LectureDub.pdb"
            (payload / "LectureDub.exe").write_bytes(b"launcher")
            dll.write_bytes(b"application")
            check_distribution(payload)
            pdb.write_bytes(b"symbols")
            with self.assertRaisesRegex(RuntimeError, "symbols"):
                check_distribution(payload)
            pdb.unlink()
            for codec in ("utf-8", "utf-16le"):
                for path in (pdb, payload.parent / "obj" / "LectureDub.pdb"):
                    with self.subTest(codec=codec, path=path):
                        dll.write_bytes(str(path).upper().encode(codec))
                        with self.assertRaisesRegex(RuntimeError, "build path"):
                            check_distribution(payload)

    def test_lock_integrity(self):
        paths = set()
        for item in assets.ASSETS:
            path = Path(item["path"])
            self.assertFalse(path.is_absolute())
            self.assertNotIn("..", path.parts)
            self.assertNotIn(path, paths)
            paths.add(path)
            self.assertGreater(item["size"], 0)
            self.assertRegex(item["sha256"], "^[a-f0-9]{64}$")
            for key in ("url", "mirror"):
                if key in item:
                    self.assertTrue(item[key].startswith("https://"))
        self.assertIn(Path("vendor/ffmpeg.tar.xz"), paths)

    def test_verify_never_downloads_and_rejects_corruption(self):
        temp = assets.ROOT / "work/tmp"
        temp.mkdir(exist_ok=True, parents=True)
        with (
            tempfile.TemporaryDirectory(dir=temp) as folder,
            patch.object(assets.subprocess, "run") as external,
        ):
            path = Path(folder) / "mock.dat"
            info = dict(
                path=str(path.relative_to(assets.ROOT)),
                size=3,
                sha256=hashlib.sha256(b"abc").hexdigest(),
            )
            with self.assertRaises(RuntimeError):
                assets.fetch(info, verify=True)
            path.write_bytes(b"abc")
            self.assertEqual(path, assets.fetch(info, verify=True))
            path.write_bytes(b"xyz")
            with self.assertRaises(RuntimeError):
                assets.fetch(info, verify=True)
            external.assert_not_called()


class RuntimeSwitch(unittest.TestCase):
    def setUp(self):
        from scripts import windows
        from lecturedub_zh.common import write

        self.installer = windows
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home, self.kit = root / "Runtime", root / "kit"
        (self.home / "work").mkdir(parents=True)
        self.kit.mkdir()
        self.model = "models/demo/model.dat"
        for name in ("packages", ".tools"):
            part = self.home / name
            part.mkdir()
            (part / ".lecturedub").write_text("managed")
            (part / "old").write_bytes(b"old version")
        (self.home / self.model).parent.mkdir(parents=True)
        (self.home / self.model).write_bytes(b"old model")
        write(self.home / "installed.json", dict(installation="before"))
        fresh = self.kit / self.model
        fresh.parent.mkdir(parents=True)
        fresh.write_bytes(b"new model")
        entry = dict(
            group="models", path=self.model, size=9, sha256=hashlib.sha256(b"new model").hexdigest()
        )
        self.enterContext(patch.object(windows, "entries", return_value=[entry]))

        def packages(src, stage):
            for name in ("packages", ".tools"):
                (stage / name).mkdir()
                (stage / name / "new").write_bytes(b"new version")

        self.enterContext(patch.object(windows, "install_packages", side_effect=packages))
        self.enterContext(patch.object(windows, "install_tools"))
        self.enterContext(patch.object(windows, "check_tree", return_value={"lib": "checksum"}))

    def test_unmanaged_runtime_never_changes_a_model(self):
        (self.home / ".tools/.lecturedub").unlink()
        with self.assertRaisesRegex(DubError, "非工作站"):
            self.installer.install(self.kit, self.home)
        self.assert_old()

    def assert_old(self):
        from lecturedub_zh.common import read

        for name in ("packages", ".tools"):
            self.assertEqual((self.home / name / "old").read_bytes(), b"old version")
        self.assertEqual((self.home / self.model).read_bytes(), b"old model")
        self.assertEqual(read(self.home / "installed.json"), dict(installation="before"))

    def test_failed_switch_and_rollback_keep_old_environment_recoverable(self):
        rename = Path.rename

        def blocked(source, dest):
            if Path(dest) == self.home / ".tools":
                raise PermissionError("busy")
            return rename(source, dest)

        with patch.object(Path, "rename", blocked), self.assertRaises(PermissionError):
            self.installer.install(self.kit, self.home)
        self.assertEqual(len(list(self.home.rglob("old"))), 2)
        self.installer.recover(self.home)
        self.assert_old()
        self.installer.recover(self.home)
        self.assert_old()

    def test_missing_previous_runtime_does_not_remove_the_only_copy(self):
        from lecturedub_zh.common import read

        rename = Path.rename

        def locked(path, dest):
            if Path(dest) == self.home / ".tools":
                raise PermissionError("busy")
            return rename(path, dest)

        with patch.object(Path, "rename", locked), self.assertRaises(PermissionError):
            self.installer.install(self.kit, self.home)
        journal = self.home / "work/installing.json"
        previous = self.home / "work" / read(journal)["installation"] / "previous/packages"
        moved = previous.rename(self.home / "elsewhere")
        with self.assertRaises(DubError):
            self.installer.recover(self.home)
        self.assertTrue((self.home / "packages/new").is_file())
        moved.rename(previous)
        self.installer.recover(self.home)
        self.assert_old()

    def test_truncated_switch_list_cannot_discard_the_previous_runtime(self):
        from lecturedub_zh.common import read, write

        rename = Path.rename

        def locked(path, dest):
            if Path(dest) == self.home / ".tools":
                raise PermissionError("busy")
            return rename(path, dest)

        with patch.object(Path, "rename", locked), self.assertRaises(PermissionError):
            self.installer.install(self.kit, self.home)
        journal = self.home / "work/installing.json"
        plan = read(journal)
        write(journal, {**plan, "changes": []})
        with self.assertRaises(DubError):
            self.installer.recover(self.home)
        self.assertEqual(len(list(self.home.rglob("old"))), 2)
        write(journal, plan)
        self.installer.recover(self.home)
        self.assert_old()

    def test_receipt_failure_rolls_back_models_and_binaries_together(self):
        original = self.installer.write

        def full(path, *args, **kwargs):
            if path == self.home / "installed.json":
                raise OSError("full")
            return original(path, *args, **kwargs)

        with patch.object(self.installer, "write", side_effect=full), self.assertRaises(OSError):
            self.installer.install(self.kit, self.home)
        self.assert_old()

    def test_upgrade_preserves_replaced_weights_and_is_repeatable(self):
        self.installer.install(self.kit, self.home)
        saved = list((self.home / "work").glob("previous-models-*/demo/model.dat"))
        self.assertEqual([item.read_bytes() for item in saved], [b"old model"])
        latest = self.home / self.model
        stamp = latest.stat().st_mtime_ns
        self.installer.install(self.kit, self.home)
        self.assertEqual(stamp, latest.stat().st_mtime_ns)
        self.assertEqual(latest.read_bytes(), b"new model")
        self.assertEqual(saved[0].read_bytes(), b"old model")
        self.assertFalse((self.home / "work/installing.json").exists())

    def pending(self, committed=False):
        from lecturedub_zh.common import read, write

        journal = self.home / "work/installing.json"

        def publish(path, *args, **kwargs):
            if path.name == "installed.json" and not committed:
                raise SystemExit
            write(path, *args, **kwargs)

        def crash(home):
            if journal.exists():
                raise SystemExit

        with (
            patch.object(self.installer, "write", publish),
            patch.object(self.installer, "recover", crash),
            self.assertRaises(SystemExit),
        ):
            self.installer.install(self.kit, self.home)
        return journal.parent / read(journal)["installation"]

    def assert_untouched(self):
        def snapshot():
            return {
                p.relative_to(self.home): p.read_bytes()
                for p in self.home.rglob("*")
                if p.is_file()
            }

        before = snapshot()
        with self.assertRaises(DubError):
            self.installer.recover(self.home)
        self.assertEqual(snapshot(), before)

    def test_previous_package_damage_blocks_the_whole_restore(self):
        stage = self.pending()
        (stage / "previous/packages/old").write_bytes(b"!" * 11)
        self.assert_untouched()

    def test_previous_model_damage_cannot_replace_a_good_candidate(self):
        stage = self.pending()
        (stage / "previous" / self.model).write_bytes(b"!" * 9)
        self.assert_untouched()

    def test_changed_tree_cannot_be_archived_as_the_new_runtime(self):
        self.pending(committed=True)
        (self.home / ".tools/new").write_bytes(b"!" * 11)
        self.assert_untouched()

    def test_partial_receipt_is_neither_the_prior_nor_the_new_install(self):
        from lecturedub_zh.common import read, write

        self.pending(committed=True)
        receipt = self.home / "installed.json"
        write(receipt, dict(installation=read(receipt)["installation"]))
        self.assert_untouched()

    def test_late_conflict_keeps_even_the_first_restorable_model_in_place(self):
        self.pending()
        (self.home / "packages" / ".lecturedub").write_text("changed")
        self.assert_untouched()

    def test_unknown_private_files_are_not_lost_by_upgrading_a_managed_tree(self):
        self.installer.install(self.kit, self.home)
        private = self.home / "packages" / "notes"
        private.write_text("personal file")
        self.installer.install(self.kit, self.home)
        self.assertEqual([p.read_text() for p in self.home.rglob("notes")], ["personal file"])

    def test_corrupt_model_after_copy_is_not_approved_by_rehashing_it(self):
        def change(stage):
            (stage / self.model).write_bytes(b"!" * 9)
            return {"lib": "checksum"}

        with (
            patch.object(self.installer, "check_tree", side_effect=change),
            self.assertRaises(DubError),
        ):
            self.installer.install(self.kit, self.home)
        self.assert_old()

    def test_replacing_undeclared_files_in_previous_models_aborts_cleanup(self):
        stage = self.pending(committed=True)
        path = stage / "previous/models/demo/extra"
        path.write_bytes(b"user data")
        self.assert_untouched()

    def test_interruption_after_partial_backup_retirement_can_resume(self):
        from lecturedub_zh.common import read

        self.pending(committed=True)
        rename = Path.rename

        def stop(source, target):
            rename(source, target)
            raise SystemExit

        with patch.object(Path, "rename", stop), self.assertRaises(SystemExit):
            self.installer.recover(self.home)
        self.installer.recover(self.home)
        self.installer.recover(self.home)
        self.assertEqual((self.home / self.model).read_bytes(), b"new model")
        self.assertTrue(read(self.home / "installed.json").get("installation"))
        self.assertEqual(
            [p.read_bytes() for p in (self.home / "work").glob("previous-models-*/demo/model.dat")],
            [b"old model"],
        )
        self.assertFalse((self.home / "work/installing.json").exists())

    def test_bad_recovery_record_cannot_select_an_unknown_directory(self):
        from lecturedub_zh.common import write

        write(self.home / "work/installing.json", dict(installation="../other", changes=[".tools"]))
        with self.assertRaises(DubError):
            self.installer.recover(self.home)
        self.assert_old()


class WindowsRelease(unittest.TestCase):
    def test_project_versions_and_build_materials(self):
        import json
        from xml.etree import ElementTree
        from desktop.build import DESKTOP, PROJECT, inputs
        from lecturedub_zh import __version__

        self.assertEqual(ElementTree.parse(PROJECT).findtext("PropertyGroup/Version"), __version__)
        manifest = ElementTree.parse(PROJECT.parent / "app.manifest")
        self.assertEqual(
            manifest.find("{urn:schemas-microsoft-com:asm.v1}assemblyIdentity").get("version"),
            __version__ + ".0",
        )
        metadata = inputs()
        for name in (
            "lecturedub_zh/project.py",
            "lecturedub_zh/pyguard/sitecustomize.py",
            "lecturedub_zh/windows-native.json",
            "requirements.lock",
            "desktop/Tests/packages.lock.json",
            "global.json",
            "desktop/installer.nsi",
            "assets.lock.json",
        ):
            self.assertIn(name, metadata)
        self.assertFalse(
            any(
                Path(name).is_absolute() or name.startswith(("jobs/", "models/", "work/"))
                for name in metadata
            )
        )

        def packages(directory):
            versions = json.loads(
                (DESKTOP / directory / "packages.lock.json").read_text(encoding="utf-8-sig")
            )
            return {
                name: (v["resolved"], v["contentHash"])
                for dependencies in versions["dependencies"].values()
                for name, v in dependencies.items()
                if v.get("type") != "Project"
            }

        actual = packages("LectureDub")
        self.assertTrue(actual)
        self.assertEqual(actual, packages("Tests"))


class RuntimeIntegrity(unittest.TestCase):
    def test_native_release_is_complete_and_detects_same_size_damage(self):
        from lecturedub_zh import offline
        from desktop.build import inventory

        files = offline.native_files()
        self.assertIn(".tools/bin/ffmpeg.exe", files)
        self.assertIn(".tools/bin/ffprobe.exe", files)
        for component in ("avcodec-", "avformat-", "avfilter-", "swresample-"):
            self.assertTrue(any(Path(name).name.startswith(component) for name in files))
        for suffix in ("audiocpp.dll", "torch_cuda.dll", "llama.dll", ".pyd"):
            self.assertTrue(any(name.endswith(suffix) for name in files))
        for name, (size, checksum) in files.items():
            self.assertGreater(size, 0)
            self.assertRegex(checksum, "^[0-9a-f]{64}$")
            self.assertTrue(name.startswith(("packages/", ".tools/")))
            self.assertNotIn("..", Path(name).parts)

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        lib = root / ".tools/bin/decoder.dll"
        lib.parent.mkdir(parents=True)
        lib.write_bytes(b"locked")
        (root / "packages").mkdir()
        (root / "packages/module.pyd").write_bytes(b"python extension")
        selected = inventory(root)
        self.assertEqual(set(selected), {".tools/bin/decoder.dll", "packages/module.pyd"})
        self.assertEqual(offline.native_issues(root, selected, verify=True), [])
        lib.write_bytes(b"broken")
        self.assertEqual(offline.native_issues(root, selected, verify=False), [])
        self.assertEqual(
            offline.native_issues(root, selected, verify=True), [".tools/bin/decoder.dll"]
        )
        lib.unlink()
        self.assertEqual(
            offline.native_issues(root, selected, verify=False), [".tools/bin/decoder.dll"]
        )

    def test_model_is_verified_before_native_load_even_on_equal_length_damage(self):
        from lecturedub_zh import offline
        from lecturedub_zh.common import write

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root / "models/speech/model.bin"
            path.parent.mkdir(parents=True)
            data = b"exact"
            path.write_bytes(data)
            write(
                root / "assets.lock.json",
                [
                    dict(
                        path="models/speech/model.bin",
                        group="models",
                        size=len(data),
                        sha256=hashlib.sha256(data).hexdigest(),
                    )
                ],
            )
            with patch.object(offline, "CODE", root), patch.object(offline, "ROOT", root):
                self.assertEqual(offline.checked_model(path), path)
                self.assertEqual(offline.checked_model(path.parent), path.parent)
                path.write_bytes(b"wrong")
                for value in (path, path.parent, root / "outside"):
                    with self.subTest(value=value), self.assertRaises(DubError) as bad:
                        offline.checked_model(value)
                    self.assertEqual(bad.exception.kind, "dependency")

    @unittest.skipUnless(os.name == "nt", "NTFS junctions")
    def test_storage_alias_cannot_enter_managed_runtime(self):
        import _winapi
        from lecturedub_zh import paths

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            runtime, link = root / "Runtime", root / "link"
            runtime.mkdir()
            _winapi.CreateJunction(str(runtime), str(link))
            try:
                with patch.object(paths, "ROOT", runtime):
                    with self.assertRaises(DubError):
                        paths.destination(link / "packages/my-task")
                    self.assertEqual(paths.destination(root / "Jobs"), root / "Jobs")
                    with self.assertRaises(DubError):
                        paths.local_path(str(root / "file.mp4") + ":alternate")
            finally:
                link.rmdir()

    @unittest.skipUnless(os.name == "nt", "Windows sharing modes")
    def test_weight_validation_lasts_only_while_read_handle_is_pinned(self):
        from lecturedub_zh import offline
        from lecturedub_zh.common import write, valid

        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        weight = root / "models/demo.bin"
        weight.parent.mkdir()
        weight.write_bytes(b"locked")
        entry = dict(
            path="models/demo.bin",
            group="models",
            size=6,
            sha256=hashlib.sha256(b"locked").hexdigest(),
        )
        write(root / "assets.lock.json", [entry])
        self.enterContext(patch.object(offline, "ROOT", root))
        self.enterContext(patch.object(offline, "CODE", root))
        with patch.object(offline, "valid", wraps=valid) as verify:
            with offline.pin_models() as held:
                self.assertEqual(list(held.values()), [False])
                with patch.object(offline, "model_checks", held):
                    offline.checked_model(weight)
                    self.assertEqual(weight.read_bytes(), b"locked")
                    with self.assertRaises(PermissionError):
                        weight.write_bytes(b"damage")
                    with self.assertRaises(PermissionError):
                        weight.rename(root / "moved")
                    offline.checked_model(weight)
                    self.assertEqual(verify.call_count, 1)
            self.assertEqual(held, {})
            with weight.open("r+b"), offline.pin_models() as blocked:
                self.assertFalse(blocked)
                offline.checked_model(weight)
                self.assertEqual(verify.call_count, 2)
            stamp = weight.stat()
            weight.write_bytes(b"damage")
            os.utime(weight, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            with offline.pin_models() as held, patch.object(offline, "model_checks", held):
                with self.assertRaises(DubError):
                    offline.checked_model(weight)
            self.assertEqual(verify.call_count, 3)

    @unittest.skipUnless(os.name == "nt", "Windows byte-range locks")
    def test_short_cleanup_gap_and_persistent_byte_lock(self):
        import threading
        import time
        from lecturedub_zh.offline import exclusive

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.lock"
            held = threading.Event()

            def transient():
                with exclusive(path):
                    held.set()
                    time.sleep(0.12)

            worker = threading.Thread(target=transient)
            worker.start()
            try:
                self.assertTrue(held.wait(5))
                with exclusive(path):
                    with self.assertRaises(DubError) as blocked, exclusive(path):
                        self.fail("exclusive lock was stolen")
                    self.assertEqual(blocked.exception.kind, "busy")
            finally:
                worker.join()
