"""Offline validation. CLI accepts a JSON array of Blender creative actions on stdin."""

import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from skydive import applications, creative
from skydive.agent import UserError
from skydive.creative import Edit, Studio

_CHECK = r"""
packets = json.loads((root / "batches.json").read_text(encoding="utf-8"))
assert bpy.app.background and bpy.app.factory_startup and not bpy.data.filepath
initial = [(obj, signature(obj)) for obj in bpy.data.objects if obj.type == "MESH"]
for packet in packets:
    (root / "request.json").write_text(json.dumps(packet), encoding="utf-8")
    poll()
    result = json.loads((root / "reply.json").read_text(encoding="utf-8"))
    assert result == [packet["id"], "ok"], result
for obj, original in initial:
    assert original == signature(obj)
report = []
from mathutils.bvhtree import BVHTree
surfaces = {}
for key, (obj, _) in owned.items():
    coordinates = [obj.matrix_world @ v.co for v in obj.data.vertices]
    faces = [list(p.vertices) for p in obj.data.polygons]
    surfaces[key] = BVHTree.FromPolygons(coordinates, faces), coordinates
for key, (obj, _) in owned.items():
    surface, world = surfaces[key]
    contacts = []
    for other, (tree, points) in surfaces.items():
        if other == key:
            continue
        if (surface.overlap(tree)
                or any(tree.find_nearest(p, 1e-5)[0] is not None for p in world)
                or any(surface.find_nearest(p, 1e-5)[0] is not None for p in points)):
            contacts.append(other)
    report.append({
        "id": key,
        "location": list(obj.location),
        "vertices": len(world),
        "faces": len(obj.data.polygons),
        "min": [min(v[i] for v in world) for i in range(3)],
        "max": [max(v[i] for v in world) for i in range(3)],
        "points": [list(v) for v in world[:16]],
        "contacts": contacts,
    })
# A manual change revokes the assistant's ability to replace that mesh.
obj = owned[packets[0]["objects"][0]["id"]][0]
obj.location.z += 1
assert edit(packets[0]["objects"]) == "changed"
(root / "report.json").write_text(json.dumps(report), encoding="utf-8")
"""


def verify_blender(edits: list[Edit]) -> list[dict]:
    """Exercise the exact production mailbox against a disposable background Blender."""
    if not edits or not all(edit.app == "blender" for edit in edits):
        raise ValueError("Expected Blender actions")
    packets = []
    state = {}
    for i, edit in enumerate(edits):
        batch, depends = creative.resolve_geometry(state, edit.objects)
        state.update({obj["id"]: creative._summary(obj) for obj in batch})
        packets.append({"id": str(i), "objects": batch, "depends": depends})
    exe = applications.resolve("Blender")
    studio = Studio()
    try:
        options = studio.prepare_blender()
        root = Path(studio._temp.name)
        (root / "batches.json").write_text(json.dumps(packets, allow_nan=False), encoding="utf-8")
        env = os.environ.copy()
        for variable in (
            "BLENDER_USER_CONFIG",
            "BLENDER_USER_SCRIPTS",
            "BLENDER_USER_DATAFILES",
            "BLENDER_USER_EXTENSIONS",
            "TMP",
            "TEMP",
            "TMPDIR",
        ):
            env[variable] = str(root)
        options[-1] += _CHECK
        result = subprocess.run(
            [str(exe), "--background", "--python-exit-code", "5", *options],
            check=False,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=40,
        )
        report = root / "report.json"
        if result.returncode or not report.is_file():
            output = (result.stdout + result.stderr).decode("utf-8", "replace")
            raise RuntimeError(f"Blender validation failed: {output[-1600:]}")
        return json.loads(report.read_text(encoding="utf-8"))
    finally:
        studio.close()


class StudioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.studio = Studio()
        self.addCleanup(self.studio.close)
        self.owner = (3, Path("trusted"))
        self.identity = self.enterContext(
            patch.object(applications, "identity", return_value=self.owner)
        )
        self.enterContext(patch.object(creative.sys, "platform", "win32"))
        self.com = self.enterContext(patch.object(creative, "_photoshop"))
        self.studio.bind("photoshop", 42, self.owner)

    async def adjust(self, *steps):
        edit = Edit.parse({"app": "ps", "adjustments": list(steps)})
        return await self.studio.apply(edit, hwnd=42)

    async def test_inspection_pins_current_document_before_network_planning(self):
        self.com.side_effect = ["32,1800,1350", "changed"]
        context = await self.studio.inspect(hwnd=42)
        self.assertEqual(context["pixels"], [1800, 1350])
        self.assertNotIn("document", context)
        with self.assertRaises(UserError):
            await self.adjust({"control": "exposure", "value": 1})
        self.assertEqual(self.com.call_args.args[0]["document"], 32)
        self.assertEqual(self.studio.context(), {})

    async def test_relative_adjustments_reuse_only_our_own_layers_and_document(self):
        self.com.side_effect = ["71,24", "71,24", "71,25"]
        await self.adjust({"control": "exposure", "delta": 0.5})
        self.assertIsNone(self.com.call_args.args[0]["document"])
        owned = self.com.call_args.args[0]["changes"][0]
        self.assertIsNone(owned["id"])
        await self.adjust(
            {"control": "last", "delta": -0.1},
            {"control": "last", "delta": -0.1},
            {"control": "last", "delta": 0.05},
        )
        params = self.com.call_args.args[0]
        self.assertEqual(params["document"], 71)
        change = params["changes"][0]
        self.assertEqual(change["id"], 24)
        self.assertEqual(change["value"], 0.35)
        self.assertEqual(change["label"], owned["label"])
        await self.adjust({"control": "contrast", "value": 15})
        self.assertIsNone(self.com.call_args.args[0]["changes"][0]["id"])
        self.assertEqual(self.studio.context()["last_control"], "contrast")
        self.assertEqual(self.studio.context()["adjustments"], {"contrast": 15, "exposure": 0.35})

    async def test_no_document_changes_on_stale_target_or_missing_control(self):
        with self.assertRaises(UserError):
            await self.adjust({"control": "last", "delta": 1})
        self.identity.return_value = (7, self.owner[1])
        with self.assertRaises(UserError):
            await self.adjust({"control": "brightness", "value": 2})
        self.com.assert_not_called()

    async def test_no_document_or_document_changed_errors(self):
        self.com.side_effect = ["empty", "2,1", "changed"]
        with self.assertRaisesRegex(UserError, "打开"):
            await self.adjust({"control": "exposure", "delta": 0.15})
        await self.adjust({"control": "exposure", "value": 5})
        with self.assertRaisesRegex(UserError, "范围"):
            await self.adjust({"control": "last", "delta": 0.25})
        with self.assertRaisesRegex(UserError, "改变"):
            await self.adjust({"control": "last", "delta": -0.25})
        self.assertEqual(self.studio.context(), {})

    async def test_mailbox_uses_fresh_response_and_removes_pending_on_cancel(self):
        self.studio.prepare_blender()
        root = Path(self.studio._temp.name)
        (root / "ready").touch()
        self.studio.bind("blender", 42, self.owner)
        edit = Edit.parse({"app": "blender", "objects": [{"id": "cone", "shape": "cylinder"}]})
        request = root / "request.json"
        (root / "reply.json").write_text('["old","ok"]')
        task = asyncio.create_task(self.studio.apply(edit, hwnd=42))
        await asyncio.sleep(0.09)
        self.assertFalse(task.done())
        data = json.loads(request.read_text(encoding="utf-8"))
        request.unlink()
        (root / "reply.json").write_text(json.dumps([data["id"], "ok"]))
        await asyncio.wait_for(task, 1)
        self.assertEqual(self.studio.context()["objects"][0]["id"], "cone")
        task = asyncio.create_task(self.studio.apply(edit, hwnd=42))
        await asyncio.sleep(0)
        self.assertTrue(request.exists())
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(request.exists())


class GeometryTests(unittest.TestCase):
    def test_arbitrary_anchor_and_shared_mesh_edge_survive_both_euler_transforms(self):
        base, follow_up = self.joint()
        parent = base.objects[0]
        items, depends = creative.resolve_geometry({"frame": parent}, follow_up.objects)
        self.assertEqual(depends, ["frame"])
        for item, local, target in (
            (items[0], [0, 0, -0.5], [0, 0, 0.5]),
            (items[1], items[1]["vertices"][0], [-0.5, -0.5, 0.5]),
            (items[1], items[1]["vertices"][1], [0.5, -0.5, 0.5]),
        ):
            actual = creative._world(item, local)
            expected = creative._world(parent, target)
            for a, b in zip(actual, expected):
                self.assertAlmostEqual(a, b, places=9)

    def test_stale_missing_and_forward_references_stop_the_batch(self):
        base, follow_up = self.joint()
        with self.assertRaises(ValueError):
            creative.resolve_geometry({}, follow_up.objects)
        with self.assertRaises(ValueError):
            creative.resolve_geometry({"frame": base.objects[0]}, follow_up.objects + base.objects)

    def joint(self):
        base = Edit.parse(
            {
                "app": "blender",
                "objects": [
                    {
                        "id": "frame",
                        "shape": "box",
                        "size": [2, 1, 3],
                        "location": [2, -1, 3],
                        "rotation": [25, -15, 42],
                    }
                ],
            }
        )
        follow_up = Edit.parse(
            {
                "app": "blender",
                "objects": [
                    {
                        "id": "cap",
                        "shape": "box",
                        "rotation": [0, 0, 45],
                        "attach": {"ref": "frame", "at": [0, 0, 0.5], "source": [0, 0, -0.5]},
                    },
                    {
                        "id": "bracket",
                        "shape": "mesh",
                        "size": [2, 0.5, 1],
                        "location": [-0.4, 2, 3],
                        "rotation": [45, 0, 20],
                        "vertices": [
                            {"ref": "frame", "at": [-0.5, -0.5, 0.5]},
                            {"ref": "frame", "at": [0.5, -0.5, 0.5]},
                            {"ref": "cap", "at": [0.5, 0.5, 0.5]},
                        ],
                        "faces": [[0, 1, 2]],
                    },
                ],
            }
        )
        return base, follow_up

    @unittest.skipUnless(os.environ.get("SKYDIVE_TEST_BLENDER") == "1", "opt-in real Blender")
    def test_shared_vertices_and_contacts_in_real_blender(self):
        from math import dist

        report = {obj["id"]: obj for obj in verify_blender(list(self.joint()))}
        self.assertIn("frame", report["bracket"]["contacts"])
        for vertex in report["bracket"]["points"][:2]:
            self.assertLess(min(dist(vertex, p) for p in report["frame"]["points"]), 1e-5)
        vertex = report["bracket"]["points"][2]
        self.assertLess(min(dist(vertex, p) for p in report["cap"]["points"]), 1e-5)

    def test_parse_rejects_script_paths_bad_numbers_or_malformed_geometry(self):
        base = {"id": "part", "shape": "box"}
        for bad in (
            {"app": "blender", "objects": [base, base]},
            {"app": "blender", "objects": [{**base, "script": "code"}]},
            {"app": "blender", "objects": [{**base, "size": [-1, 1, 1]}]},
            {"app": "blender", "objects": [{**base, "id": "../outside"}]},
            {"app": "blender", "objects": [{**base, "rotation": [0, float("nan"), 0]}]},
            {
                "app": "blender",
                "objects": [
                    {
                        "id": "a",
                        "shape": "mesh",
                        "vertices": [[0, 0, 0], [1, 0, 0], [1, 1, 1]],
                        "faces": [[0, 1, 3]],
                    }
                ],
            },
            {"app": "photoshop", "adjustments": [{"control": "brightness", "value": True}]},
            {"app": "photoshop", "adjustments": [{"control": "contrast", "delta": 101}]},
            {"app": "photoshop", "adjustments": [{"control": "exposure", "id": 2, "value": 1}]},
            {"app": "photoshop", "adjustments": [{"control": "last", "value": 1, "delta": 1}]},
        ):
            with self.subTest(bad):
                self.assertRaises(ValueError, Edit.parse, bad)

    @unittest.skipUnless(os.environ.get("SKYDIVE_TEST_BLENDER") == "1", "opt-in real Blender")
    def test_background_blender_adds_objects_and_rejects_user_edits(self):
        base = Edit.parse(
            {
                "app": "blender",
                "objects": [
                    {
                        "id": "support",
                        "shape": "cylinder",
                        "size": [1, 1, 4],
                        "location": [2, 0, 2],
                    },
                    {"id": "beam", "shape": "box", "size": [5, 1, 1], "location": [0, 0, 4]},
                ],
            }
        )
        next_step = Edit.parse(
            {
                "app": "blender",
                "objects": [
                    {"id": "beam", "shape": "box", "size": [6, 1, 1], "location": [0, 0, 4]},
                    {"id": "ball", "shape": "sphere", "location": [0, 0, 5]},
                    {
                        "id": "panel",
                        "shape": "mesh",
                        "vertices": [[0, 0, 0], [1, 0, 0], [1, 1, 1]],
                        "faces": [[0, 1, 2]],
                    },
                ],
            }
        )
        report = {obj["id"]: obj for obj in verify_blender([base, next_step])}
        self.assertEqual(set(report), {"support", "beam", "ball", "panel"})
        self.assertEqual(report["beam"]["min"], [-3, -0.5, 3.5])
        self.assertEqual(report["support"]["max"][2], 4)
        self.assertEqual(report["panel"]["faces"], 1)


if __name__ == "__main__":
    batch = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    print(json.dumps(verify_blender([Edit.parse(item) for item in batch])))
