"""Tests for renamekit. Run from the project root:

    python3 -m unittest discover -s tests -v
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import renamekit
from renamekit import (
    ConflictError,
    TemplateError,
    apply_plan,
    main,
    plan_renames,
    render_template,
)


class RenamekitTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def make(self, relative, content="x", mtime=None):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def names(self, directory=None):
        directory = directory or self.root
        return sorted(p.name for p in directory.iterdir())


class TestTemplateRendering(unittest.TestCase):
    def test_full_template_with_zero_padded_seq(self):
        rendered = render_template(
            "{date}_{scene}_{seq:03d}{ext}",
            seq=7,
            scene="kitchen",
            name="IMG_0001",
            ext=".jpg",
            when=datetime(2026, 12, 14, 8, 30, 5),
        )
        self.assertEqual(rendered, "2026-12-14_kitchen_007.jpg")

    def test_all_placeholders(self):
        rendered = render_template(
            "{year}{month}{day}-{time}-{datetime}-{parent}-{stem}-{name}"
            "-{filename}-{ext_no_dot}-{n}-{index}{ext}",
            seq=3,
            parent="shoot",
            name="clip",
            ext="mp4",  # dot is added when missing
            when=datetime(2026, 1, 2, 3, 4, 5),
        )
        self.assertEqual(
            rendered,
            "20260102-030405-20260102-030405-shoot-clip-clip-clip.mp4-mp4-3-3.mp4",
        )

    def test_file_without_extension(self):
        rendered = render_template(
            "{name}_{seq:02d}{ext}", seq=1, name="notes", ext=""
        )
        self.assertEqual(rendered, "notes_01")

    def test_literal_braces(self):
        self.assertEqual(
            render_template("{{seq}}_{seq}", seq=5), "{seq}_5"
        )

    def test_unknown_placeholder_rejected(self):
        with self.assertRaises(TemplateError):
            render_template("{camera}_{seq}", seq=1)

    def test_positional_placeholder_rejected(self):
        with self.assertRaises(TemplateError):
            render_template("{}_x", seq=1)

    def test_bad_format_spec_rejected(self):
        with self.assertRaises(TemplateError):
            render_template("{seq:03s}", seq=1)

    def test_path_separator_in_rendered_name_rejected(self):
        with self.assertRaises(TemplateError):
            render_template("{scene}_{seq}{ext}", seq=1, scene="a/b", ext=".jpg")

    def test_empty_rendered_name_rejected(self):
        with self.assertRaises(TemplateError):
            render_template("{scene}", seq=1, scene="")


class TestDryRunAndApply(RenamekitTestCase):
    def test_dry_run_via_cli_changes_nothing(self):
        self.make("b.jpg")
        self.make("a.jpg")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(
                [str(self.root), "--template", "take_{seq:03d}{ext}"]
            )
        self.assertEqual(code, 0)
        self.assertEqual(self.names(), ["a.jpg", "b.jpg"])  # untouched
        self.assertIn("Dry run", out.getvalue())
        self.assertIn("take_001.jpg", out.getvalue())

    def test_apply_via_cli_renames_in_sorted_order(self):
        self.make("b.jpg", content="B")
        self.make("a.jpg", content="A")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(
                [
                    str(self.root),
                    "--template",
                    "take_{seq:03d}{ext}",
                    "--apply",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(self.names(), ["take_001.jpg", "take_002.jpg"])
        # Sorted order: a.jpg became take_001, b.jpg became take_002.
        self.assertEqual((self.root / "take_001.jpg").read_text(), "A")
        self.assertEqual((self.root / "take_002.jpg").read_text(), "B")
        self.assertIn("Renamed 2 file(s)", out.getvalue())

    def test_plan_then_apply_via_api(self):
        self.make("clip.mp4")
        plan = plan_renames([self.root], "{scene}_{seq:02d}{ext}", scene="intro")
        self.assertEqual([p.target.name for p in plan], ["intro_01.mp4"])
        self.assertTrue((self.root / "clip.mp4").exists())  # plan only
        done = apply_plan(plan)
        self.assertEqual(len(done), 1)
        self.assertEqual(self.names(), ["intro_01.mp4"])

    def test_date_comes_from_file_mtime(self):
        # Local noon on 2026-12-14, whatever the machine timezone is.
        noon = datetime(2026, 12, 14, 12, 0, 0).timestamp()
        self.make("photo.jpg", mtime=noon)
        plan = plan_renames([self.root], "{date}_{seq}{ext}")
        self.assertEqual(plan[0].target.name, "2026-12-14_1.jpg")

    def test_scene_defaults_to_parent_folder_name(self):
        self.make("kitchen/IMG_1.jpg")
        plan = plan_renames(
            [self.root / "kitchen"], "{scene}_{seq:03d}{ext}"
        )
        self.assertEqual(plan[0].target.name, "kitchen_001.jpg")

    def test_start_offset(self):
        self.make("a.jpg")
        self.make("b.jpg")
        plan = plan_renames(
            [self.root], "s{seq:03d}{ext}", start=42
        )
        self.assertEqual(
            [p.target.name for p in plan], ["s042.jpg", "s043.jpg"]
        )

    def test_negative_start_rejected(self):
        self.make("a.jpg")
        with self.assertRaises(ValueError):
            plan_renames([self.root], "s{seq}{ext}", start=-1)

    def test_unchanged_file_is_reported_and_skipped(self):
        self.make("take_001.jpg")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(
                [
                    str(self.root),
                    "--template",
                    "take_{seq:03d}{ext}",
                    "--apply",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(self.names(), ["take_001.jpg"])
        self.assertIn("1 unchanged", out.getvalue())

    def test_no_matches_is_not_an_error(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main([str(self.root), "--ext", "mp4"])
        self.assertEqual(code, 0)
        self.assertIn("No files matched", out.getvalue())


class TestConflicts(RenamekitTestCase):
    def test_existing_target_rejects_whole_batch(self):
        self.make("a.jpg", content="A")
        self.make("b.jpg", content="B")
        self.make("take_002.jpg", content="KEEP")
        # a -> take_001 (free), b -> take_002 (exists), take_002 -> take_003.
        with self.assertRaises(ConflictError) as ctx:
            plan_renames([self.root], "take_{seq:03d}{ext}")
        self.assertTrue(any("already exists" in c for c in ctx.exception.conflicts))
        # Nothing was renamed.
        self.assertEqual(self.names(), ["a.jpg", "b.jpg", "take_002.jpg"])

    def test_duplicate_targets_rejected(self):
        self.make("a.jpg")
        self.make("b.jpg")
        # No {seq}: both files render the same target.
        with self.assertRaises(ConflictError):
            plan_renames([self.root], "same{ext}", scene="x")
        self.assertEqual(self.names(), ["a.jpg", "b.jpg"])

    def test_swap_would_overwrite_each_other_and_is_rejected(self):
        self.make("one.jpg", content="1")
        self.make("two.jpg", content="2")
        # Sorted: one.jpg -> two.jpg, two.jpg -> one.jpg would need a
        # template keyed on the old name; emulate via two explicit plans
        # is not possible, so use name-based mapping through {name} is
        # identity. Instead verify the general rule directly:
        plan = [
            renamekit.PlannedRename(
                source=self.root / "one.jpg", target=self.root / "two.jpg"
            ),
            renamekit.PlannedRename(
                source=self.root / "two.jpg", target=self.root / "one.jpg"
            ),
        ]
        with self.assertRaises(ConflictError):
            apply_plan(plan)
        self.assertEqual((self.root / "one.jpg").read_text(), "1")
        self.assertEqual((self.root / "two.jpg").read_text(), "2")

    def test_conflict_via_cli_exits_nonzero_and_renames_nothing(self):
        self.make("a.jpg")
        self.make("b.jpg")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = main(
                [str(self.root), "--template", "same{ext}", "--apply"]
            )
        self.assertEqual(code, 1)
        self.assertIn("Nothing was renamed", err.getvalue())
        self.assertEqual(self.names(), ["a.jpg", "b.jpg"])

    def test_apply_revalidates_against_newly_created_target(self):
        self.make("a.jpg")
        plan = plan_renames([self.root], "take_{seq:03d}{ext}")
        self.make("take_001.jpg", content="NEW")  # appears after planning
        with self.assertRaises(ConflictError):
            apply_plan(plan)
        self.assertEqual((self.root / "a.jpg").read_text(), "x")
        self.assertEqual((self.root / "take_001.jpg").read_text(), "NEW")


class TestRecursiveAndFiltering(RenamekitTestCase):
    def setUp(self):
        super().setUp()
        self.make("top.jpg")
        self.make("notes.txt")
        self.make("kitchen/k1.jpg")
        self.make("kitchen/k2.png")
        self.make("bedroom/b1.jpg")

    def test_non_recursive_only_top_level(self):
        plan = plan_renames([self.root], "x{seq:03d}{ext}")
        self.assertEqual(
            sorted(p.source.name for p in plan), ["notes.txt", "top.jpg"]
        )

    def test_recursive_descends_into_subfolders(self):
        plan = plan_renames([self.root], "x{seq:03d}{ext}", recursive=True)
        self.assertEqual(len(plan), 5)
        # Renames stay in each file's own folder.
        for item in plan:
            self.assertEqual(item.source.parent, item.target.parent)

    def test_recursive_scene_per_folder(self):
        plan = plan_renames(
            [self.root], "{scene}_{seq:03d}{ext}", recursive=True,
            extensions="jpg",
        )
        by_source = {str(p.source.relative_to(self.root)): p.target.name
                     for p in plan}
        self.assertEqual(by_source["kitchen/k1.jpg"], "kitchen_002.jpg")
        self.assertEqual(by_source["bedroom/b1.jpg"], "bedroom_001.jpg")

    def test_extension_filter_forms_and_case(self):
        self.make("extra.JPG")
        for extensions in ("jpg", ".jpg", "*.jpg", ["JPG"], "jpg,png"):
            plan = plan_renames([self.root], "x{seq}{ext}", extensions=extensions)
            suffixes = {p.source.suffix.casefold() for p in plan}
            self.assertTrue(suffixes <= {".jpg", ".png"}, extensions)
            self.assertIn(".jpg", suffixes, extensions)
        plan = plan_renames([self.root], "x{seq}{ext}", extensions="jpg,png")
        self.assertEqual(
            sorted(p.source.name for p in plan), ["extra.JPG", "top.jpg"]
        )

    def test_extension_filter_via_cli_repeatable(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(
                [
                    str(self.root),
                    "--template",
                    "x{seq}{ext}",
                    "--ext",
                    "jpg",
                    "--ext",
                    "txt",
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("2 file(s) would be renamed", out.getvalue())

    def test_hidden_files_skipped_unless_requested(self):
        self.make(".hidden.jpg")
        plan = plan_renames([self.root], "x{seq}{ext}", extensions="jpg")
        self.assertNotIn(".hidden.jpg", [p.source.name for p in plan])
        plan = plan_renames(
            [self.root], "x{seq}{ext}", extensions="jpg", include_hidden=True
        )
        self.assertIn(".hidden.jpg", [p.source.name for p in plan])

    def test_explicit_file_arguments_and_dedup(self):
        target = self.root / "top.jpg"
        plan = plan_renames([target, target, self.root / "notes.txt"],
                             "x{seq}{ext}")
        self.assertEqual(len(plan), 2)

    def test_missing_path_raises(self):
        with self.assertRaises(FileNotFoundError):
            plan_renames([self.root / "nope"], "x{seq}{ext}")


if __name__ == "__main__":
    unittest.main()
