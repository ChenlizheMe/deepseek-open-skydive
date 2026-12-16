"""Typed, incremental edits to assistant-owned objects. Never save the user's document."""

import asyncio
import json
import math
import re
import secrets
import sys
import tempfile
from dataclasses import dataclass
from itertools import product
from pathlib import Path

from . import applications
from .preferences import KEY_PATTERN

GUIDE = """
已明确打开创作软件后可用 creative 动作。仅编辑助手拥有的对象，禁止 Python、终端、插件或其他脚本替代。按用户意图推理结构和尺寸，保留上下文中已有对象。
Blender 使用 {"action":"creative","app":"blender","objects":[{"id":"柱1","shape":"cylinder","location":[0,0,1],"size":[0.3,0.3,2],"rotation":[0,0,0]}],"message":"添加圆柱"}。
一批最多32个。shape 可选 box、sphere、cylinder 或 mesh。坐标右手系，Z 向上，location 为中心，size 为三轴尺寸，rotation 为 XYZ 旋转角度，均可省略。mesh 另需局部 vertices 三维坐标和 faces 顶点下标数组，从0开始，size 为缩放。新 id 新增对象，同 id 完整更新该对象，未列出的保留。依据已有几何确定新增物体的相对位置。
仅添加所请求部分。bounds 为世界坐标包围盒 [最小角,最大角]。整体平移对接可加 "attach":{"source":[0,0,-0.5],"ref":"柱1","at":[0,0,0.5]}，自动让自身 source 与参照物 at 重合，覆盖 location。ref 只能是已有或本批更早的对象 id。source 和 at 都是缩放旋转前的局部点，box 范围 [-0.5,0.5]，顶面 z=0.5，底面 z=-0.5。任意旋转由客户端精确处理。
接触面、共边或斜面优先使用 mesh，避免凭估计倾角和中心定位旋转盒。mesh 的 vertices 中每个点既可写 [x,y,z]，也可直接复用已有对象的点 {"ref":"柱1","at":[0,0,0.5]}。连续添加承接构件时，明确复用真实承接边两端顶点。请优先用 ref，不要只对齐高度，让实体真正接触。外伸边另加顶点，不能替代接触点。完整结构需要封闭时补齐侧面和端面。mesh 若用世界坐标，省略 location、size、rotation。
共边示例 {"id":"面板","shape":"mesh","vertices":[{"ref":"支座","at":[-0.5,0.5,0.5]},{"ref":"支座","at":[0.5,0.5,0.5]},[0,2,4]],"faces":[[0,1,2]]}。顶点引用只能写 ref 和 at，faces 每个面只写整数下标。请勿输出对象列表以外的解释或额外参数。
Photoshop 使用 {"action":"creative","app":"photoshop","adjustments":[{"control":"exposure","delta":0.25}],"message":"提高曝光"}。
只处理当前已打开的一份文档，每项二选一 delta 相对改变量或 value 绝对值。control 支持 exposure 曝光EV[-5,5]、brightness 亮度[-150,150]、contrast 对比度[-100,100]、last 上一控制项。增减一点用小幅 delta，连续口述可依次给出多项。每项复用助手的可编辑调整图层。用户仅询问状态时不要改动文档。
"""

_RANGES = {"exposure": 5, "brightness": 150, "contrast": 100}
_LABELS = {"exposure": "曝光", "brightness": "亮度", "contrast": "对比度", "last": "上一项"}


def _number(value, limit):
    if type(value) not in (int, float) or not -limit <= value <= limit:
        raise ValueError("数值超出允许范围")
    return value


def _vector(values):
    if not isinstance(values, list) or len(values) != 3:
        raise ValueError("需要三维坐标")
    return [_number(n, 10000) for n in values]


def _reference(value, *, attach=False):
    expected = {"ref", "at", "source"} if attach else {"ref", "at"}
    if not isinstance(value, dict) or value.keys() != expected:
        raise ValueError("对接点参数无效")
    ref = value["ref"]
    if not isinstance(ref, str) or not re.fullmatch(r"[\w -]{1,40}", ref):
        raise ValueError("需要已有对象作为对接目标")
    point = {"ref": ref, "at": _vector(value["at"])}
    if attach:
        point["source"] = _vector(value["source"])
    return point


def _rotate(vector, angles, *, inverse=False):
    """Blender's XYZ Euler rotation and its inverse, in the object's own axes."""
    values = list(vector)
    for axis in (2, 1, 0) if inverse else (0, 1, 2):
        angle = math.radians(angles[axis])
        sine, cosine = math.sin(-angle if inverse else angle), math.cos(angle)
        i, j = (axis + 1) % 3, (axis + 2) % 3
        x, y = values[i], values[j]
        values[i] = x * cosine - y * sine
        values[j] = x * sine + y * cosine
    return values


def _world(obj, point):
    offset = _rotate([n * scale for n, scale in zip(point, obj["size"])], obj["rotation"])
    return [n + origin for n, origin in zip(offset, obj["location"])]


def _local(obj, world):
    offset = [n - origin for n, origin in zip(world, obj["location"])]
    point = _rotate(offset, obj["rotation"], inverse=True)
    return _vector([n / scale for n, scale in zip(point, obj["size"])])


def resolve_geometry(existing, objects):
    """Resolve references before mutation. A forward reference cannot silently use stale data."""
    pending = {obj["id"] for obj in objects}
    resolved, depends = {}, set()

    def target(ref):
        key = ref["ref"]
        if key in pending or (key not in existing and key not in resolved):
            raise ValueError("对接目标不存在或尚未创建")
        if key not in resolved:
            depends.add(key)
        return _world(resolved.get(key) or existing[key], ref["at"])

    for spec in objects:
        obj = spec.copy()
        anchor = obj.pop("attach", None)
        if anchor:
            obj["location"] = [0, 0, 0]
            offset = _world(obj, anchor["source"])
            obj["location"] = _vector([n - d for n, d in zip(target(anchor), offset)])
        if obj["shape"] == "mesh":
            obj["vertices"] = [
                _local(obj, target(v)) if isinstance(v, dict) else v for v in obj["vertices"]
            ]
        resolved[obj["id"]] = obj
        pending.remove(obj["id"])
    return list(resolved.values()), sorted(depends)


def _summary(obj):
    result = {k: v for k, v in obj.items() if k not in ("vertices", "faces")}
    if obj["shape"] == "mesh":
        points = obj["vertices"]
        result["vertices"] = points[:32]
    elif obj["shape"] == "box":
        points = product((-0.5, 0.5), repeat=3)
    else:
        return result
    world = [_world(obj, p) for p in points]
    result["bounds"] = [[round(f(axis), 6) for axis in zip(*world)] for f in (min, max)]
    return result


def _object(item):
    allowed = {"id", "shape", "location", "size", "rotation", "attach"}
    label, shape = item.get("id"), item.get("shape")
    if not (
        isinstance(label, str)
        and re.fullmatch(r"[\w -]{1,40}", label)
        and label.strip() == label
        and not KEY_PATTERN.search(label)
        and shape in ("box", "sphere", "cylinder", "mesh")
    ):
        raise ValueError("模型对象参数无效")
    result = {
        "id": label,
        "shape": shape,
        "location": _vector(item.get("location", [0, 0, 0])),
        "size": _vector(item.get("size", [1, 1, 1])),
        "rotation": _vector(item.get("rotation", [0, 0, 0])),
    }
    if min(result["size"]) < 0.0001:
        raise ValueError("模型尺寸必须为正")
    if "attach" in item:
        result["attach"] = _reference(item["attach"], attach=True)
    if shape == "mesh":
        allowed.update(("vertices", "faces"))
        vertices, faces = item.get("vertices"), item.get("faces")
        if not isinstance(vertices, list) or not 3 <= len(vertices) <= 256:
            raise ValueError("网格需要 3 到 256 个顶点")
        if not isinstance(faces, list) or not 1 <= len(faces) <= 256:
            raise ValueError("网格需要 1 到 256 个面")
        for face in faces:
            if (
                not isinstance(face, list)
                or not 3 <= len(face) <= 32
                or not all(type(i) is int and 0 <= i < len(vertices) for i in face)
                or len(set(face)) != len(face)
            ):
                raise ValueError("网格面下标无效")
        result["vertices"] = [
            _reference(v) if isinstance(v, dict) else _vector(v) for v in vertices
        ]
        result["faces"] = [face.copy() for face in faces]
    if item.keys() - allowed:
        raise ValueError("不支持此对象属性")
    return result


def _adjustment(item):
    control = item.get("control")
    if not isinstance(control, str) or control not in _LABELS:
        raise ValueError("未知的调整项")
    key = "delta" if "delta" in item else "value"
    if item.keys() != {"control", key}:
        raise ValueError("请指定相对或绝对调整值")
    value = _number(item[key], _RANGES.get(control, 150))
    if control in ("brightness", "contrast") and value != int(value):
        raise ValueError("亮度和对比度需要整数")
    return {"control": control, key: value}


@dataclass(frozen=True)
class Edit:
    app: str
    objects: tuple = ()
    adjustments: tuple = ()

    @classmethod
    def parse(cls, data: dict) -> "Edit":
        if not isinstance(data, dict) or not isinstance(data.get("app"), str):
            raise ValueError("请指定创作应用")  # noqa: TRY004 - tool parser contract
        app = data["app"].strip().lower()
        if app == "ps":
            app = "photoshop"
        if app not in ("blender", "photoshop"):
            raise ValueError("不支持此创作应用")
        field = "objects" if app == "blender" else "adjustments"
        items = data.get(field)
        if (
            data.keys() - {"action", "message", "app", field}
            or not isinstance(items, list)
            or not 1 <= len(items) <= 32
            or not all(isinstance(item, dict) for item in items)
        ):
            raise ValueError("创作参数无效")
        if app == "photoshop":
            return cls(app, adjustments=tuple(_adjustment(item) for item in items))
        objects = tuple(_object(item) for item in items)
        if len({item["id"] for item in objects}) != len(objects):
            raise ValueError("同一批不能重复对象名")
        return cls(app, objects=objects)

    @property
    def preview(self):
        if self.objects:
            names = "、".join(obj["id"] for obj in self.objects)
            return f"Blender · 新增或更新 {len(self.objects)} 个助手对象\n{names}"
        parts = []
        for op in self.adjustments:
            value = f"{op['delta']:+g}" if "delta" in op else f"设为 {op['value']:g}"
            parts.append(f"{_LABELS[op['control']]} {value}")
        return "Photoshop · 当前文档的助手调整图层\n" + "、".join(parts)


# Fixed source, passed directly to a fresh, factory-startup Blender process. The
# private mailbox transports only validated data. The timer runs on Blender's
# main thread and is automatically removed on file load (persistent=False).
_BLENDER = r"""
import bpy
import bmesh
import json
import math
from pathlib import Path

root = Path(MAILBOX)
owned = {}
scene = bpy.context.scene
if bpy.context.window:
    bpy.context.preferences.view.show_splash = False
    scene = bpy.data.scenes.new("Open Skydive")
    bpy.context.window.scene = scene


def signature(obj):
    data = obj.data
    return (
        obj.name, data.name, tuple(tuple(row) for row in obj.matrix_basis),
        tuple(tuple(v.co) for v in data.vertices),
        tuple(tuple(p.vertices) for p in data.polygons),
        tuple(obj.users_collection), data.users, len(data.materials),
        len(obj.modifiers), obj.parent, data.shape_keys,
    )


def make_mesh(item):
    mesh = bpy.data.meshes.new("Skydive " + item["id"])
    if item["shape"] == "mesh":
        mesh.from_pydata(item["vertices"], [], item["faces"])
    else:
        bm = bmesh.new()
        try:
            if item["shape"] == "box":
                bmesh.ops.create_cube(bm, size=1)
            elif item["shape"] == "sphere":
                bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=0.5)
            elif item["shape"] == "cylinder":
                bmesh.ops.create_cone(bm, cap_ends=True, segments=32, radius1=0.5,
                                      radius2=0.5, depth=1)
            else:
                raise ValueError()
            bm.to_mesh(mesh)
        finally:
            bm.free()
    if mesh.validate():
        raise ValueError()
    mesh.update()
    return mesh


def edit(items, dependencies=()):
    if bpy.context.scene != scene or bpy.context.mode != "OBJECT":
        return "scene"
    for key in {*dependencies, *(item["id"] for item in items)}:
        prior = owned.get(key)
        if key in dependencies and not prior:
            return "changed"
        if prior:
            obj, original = prior
            if obj.name not in scene.objects or original != signature(obj):
                return "changed"
    pending = [(item, make_mesh(item)) for item in items]
    for item, mesh in pending:
        key = item["id"]
        if key in owned:
            obj, _ = owned[key]
            obj.data = mesh
        else:
            obj = bpy.data.objects.new("Skydive " + key, mesh)
            scene.collection.objects.link(obj)
        obj.location = item["location"]
        obj.rotation_euler = [math.radians(v) for v in item["rotation"]]
        obj.scale = item["size"]
        owned[key] = obj, signature(obj)
    bpy.context.view_layer.update()
    if not bpy.app.background and bpy.ops.ed.undo_push.poll():
        bpy.ops.ed.undo_push(message="Open Skydive")
    return "ok"


def poll():
    if not root.exists():
        return None
    request = root / "request.json"
    if request.is_file():
        try:
            packet = json.loads(request.read_text(encoding="utf-8"))
            request.unlink()
            try:
                result = edit(packet["objects"], packet.get("depends", ()))
            except (ReferenceError, RuntimeError, ValueError, KeyError, TypeError):
                result = "changed"
            reply = root / "reply.tmp"
            reply.write_text(json.dumps([packet["id"], result]), encoding="utf-8")
            reply.replace(root / "reply.json")
        except OSError:
            pass
    return 0.1


bpy.app.timers.register(poll)
(root / "ready").touch()
"""


# ExtendScript receives only validated scalar controls and IDs. Lookup never
# falls back to the currently selected layer if the assistant's layer vanished.
_PHOTOSHOP = r"""
(function (params) {
    var s = stringIDToTypeID, c = charIDToTypeID;
    if (!app.documents.length) return "empty";
    var doc = app.activeDocument;
    if (params.document && doc.id != params.document) return "changed";
    if (params.inspect) {
        return [doc.id, Math.round(doc.width.as("px")), Math.round(doc.height.as("px"))].join(",");
    }
    var prior = doc.activeLayer, ids = [doc.id], i;
    function lookup(group, id) {
        for (var j = 0; j < group.layers.length; j++) {
            var layer = group.layers[j];
            if (layer.id == id) return layer;
            if (layer.typename == "LayerSet") {
                var found = lookup(layer, id);
                if (found) return found;
            }
        }
        return null;
    }
    for (i = 0; i < params.changes.length; i++) {
        var check = params.changes[i];
        if (!check.id) continue;
        var owned = lookup(doc, check.id);
        if (!owned || owned.name != check.label || owned.allLocked) return "changed";
    }
    try {
        for (i = 0; i < params.changes.length; i++) {
            var item = params.changes[i], values = new ActionDescriptor(), kind;
            if (item.control == "exposure") {
                kind = s("exposure");
                values.putDouble(kind, item.value);
                values.putDouble(s("offset"), 0);
                values.putDouble(s("gammaCorrection"), 1);
            } else {
                kind = c("BrgC");
                values.putInteger(c("Brgh"), item.control == "brightness" ? item.value : 0);
                values.putInteger(c("Cntr"), item.control == "contrast" ? item.value : 0);
                values.putBoolean(s("useLegacy"), false);
            }
            var op = new ActionDescriptor(), ref = new ActionReference();
            if (item.id) {
                ref.putIdentifier(s("adjustmentLayer"), item.id);
                op.putReference(s("null"), ref);
                op.putObject(s("to"), kind, values);
                executeAction(s("set"), op, DialogModes.NO);
                ids.push(item.id);
            } else {
                ref.putClass(s("adjustmentLayer"));
                op.putReference(s("null"), ref);
                var layer = new ActionDescriptor();
                layer.putString(s("name"), item.label);
                layer.putObject(s("type"), kind, values);
                op.putObject(s("using"), s("adjustmentLayer"), layer);
                executeAction(s("make"), op, DialogModes.NO);
                ids.push(doc.activeLayer.id);
            }
        }
    } finally {
        if (doc.activeLayer.id != prior.id) doc.activeLayer = prior;
    }
    return ids.join(",");
})(PARAMETERS)
"""


def _photoshop(parameters, executable):
    import pythoncom
    from win32com.client import GetActiveObject

    pythoncom.CoInitialize()
    try:
        app = GetActiveObject("Photoshop.Application")
        if Path(str(app.Path)).resolve() != executable.parent.resolve():
            raise RuntimeError("Different Photoshop installation")
        script = _PHOTOSHOP.replace("PARAMETERS", json.dumps(parameters, allow_nan=False))
        return str(app.DoJavaScript(script))
    except pythoncom.com_error:
        raise RuntimeError("Photoshop COM unavailable") from None
    finally:
        pythoncom.CoUninitialize()


class Studio:
    def __init__(self):
        self._temp = None
        self._bindings = {}
        self._objects = {}
        self._layers = {}
        self._document = None
        self._dimensions = None
        self._tag = secrets.token_hex(4)
        self._last = None
        self._active = None
        self._lock = asyncio.Lock()

    @property
    def blender_pid(self):
        binding = self._bindings.get("blender")
        return binding[1][0] if binding else None

    @property
    def hwnd(self):
        binding = self._bindings.get(self._active)
        return binding[0] if binding else None

    def prepare_blender(self):
        self.close()
        self._temp = tempfile.TemporaryDirectory(prefix="skydive-", ignore_cleanup_errors=True)
        source = f"MAILBOX = {self._temp.name!r}\n" + _BLENDER
        return ["--factory-startup", "--disable-autoexec", "--python-expr", source]

    def ready(self):
        return self._temp is not None and (Path(self._temp.name) / "ready").is_file()

    def close(self):
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None
        self._objects.clear()
        self._bindings.clear()
        self._layers.clear()
        self._active = self._last = self._document = self._dimensions = None

    def bind(self, app, hwnd, owner):
        if app == "photoshop" and self._bindings.get(app) != (hwnd, owner):
            self._layers.clear()
            self._document = self._last = self._dimensions = None
            self._tag = secrets.token_hex(4)
        self._bindings[app] = hwnd, owner
        self._active = app

    def context(self):
        if self._active == "blender":
            return {"app": "blender", "objects": list(self._objects.values())}
        if self._active == "photoshop":
            return {
                "app": "photoshop",
                "adjustments": {k: v["value"] for k, v in self._layers.items()},
                "last_control": self._last,
                "pixels": self._dimensions,
            }
        return {}

    def _check(self, app, hwnd):
        from .agent import UserError

        bound = self._bindings.get(app)
        if not bound or bound[0] != hwnd or applications.identity(hwnd) != bound[1]:
            raise UserError("创作窗口已改变，请重新指定要打开的应用")

    async def inspect(self, *, hwnd: int) -> dict:
        """Pin the active document before network planning, without exposing its name."""
        from .agent import UserError

        async with self._lock:
            self._check(self._active, hwnd)
            if self._active == "photoshop":
                raw = await self._call_photoshop({"document": self._document, "inspect": True})
                if len(raw) != 3 or self._document not in (None, raw[0]):
                    raise UserError("Photoshop 文档已改变，已停止")
                self._document, *self._dimensions = raw
            return self.context()

    async def apply(self, edit: Edit, *, hwnd: int) -> str:
        async with self._lock:
            self._check(edit.app, hwnd)
            self._active = edit.app
            if edit.app == "blender":
                return await self._model(edit.objects)
            return await self._adjust(edit.adjustments)

    async def _model(self, objects):
        from .agent import UserError

        if not self.ready():
            raise UserError("请先通过助手打开 Blender 的独立建模场景")
        if len(set(self._objects).union(obj["id"] for obj in objects)) > 256:
            raise UserError("当前会话已达到 256 个对象")
        root = Path(self._temp.name)
        packet_id = secrets.token_hex(16)
        request = root / "request.json"
        reply = root / "reply.json"
        try:
            objects, depends = resolve_geometry(self._objects, objects)
        except ValueError as exc:
            raise UserError(str(exc)) from None
        payload = json.dumps(
            {"id": packet_id, "objects": objects, "depends": depends}, allow_nan=False
        )
        try:
            temporary = root / "request.tmp"
            temporary.write_text(payload, encoding="utf-8")
            temporary.replace(request)
            async with asyncio.timeout(5):
                while True:
                    await asyncio.sleep(0.06)
                    if reply.is_file():
                        message_id, result = json.loads(reply.read_text(encoding="utf-8"))
                        if message_id == packet_id:
                            break
        except (OSError, ValueError, TimeoutError):
            raise UserError("Blender 未确认操作，请检查场景是否已切换") from None
        finally:
            request.unlink(missing_ok=True)
        if result != "ok":
            raise UserError("场景或模型已被修改，已停止，请检查 Blender")
        for obj in objects:
            self._objects[obj["id"]] = _summary(obj)
        return f"Blender 已更新 {len(objects)} 个对象，共 {len(self._objects)} 个"

    async def _call_photoshop(self, params):
        from .agent import UserError

        if sys.platform != "win32":
            raise UserError("Photoshop 调整图层目前需要 Windows")
        executable = self._bindings["photoshop"][1][1]
        try:
            raw = await asyncio.to_thread(_photoshop, params, executable)
        except (OSError, RuntimeError, ImportError, ValueError, AttributeError):
            raise UserError("Photoshop 未确认调整，请检查 COM 和当前文档") from None
        if raw == "empty":
            raise UserError("请先在 Photoshop 中打开要调整的照片")
        if not re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*)+", raw):
            self._bindings.pop("photoshop", None)
            self._active = None
            raise UserError("当前文档或调整图层已改变，请重新指定 Photoshop")
        return [int(n) for n in raw.split(",")]

    async def _adjust(self, adjustments):
        from .agent import UserError

        changed = {}
        last = self._last
        for step in adjustments:
            control = step["control"] if step["control"] != "last" else last
            if not control:
                raise UserError("请先指定调整曝光、亮度或对比度")
            previous = changed.get(control, self._layers.get(control, {}))
            value = step.get("value", previous.get("value", 0) + step.get("delta", 0))
            if abs(value) > _RANGES[control] or (control != "exposure" and int(value) != value):
                raise UserError("调整值超出范围，已停止")
            changed[control] = {
                "control": control,
                "value": round(value, 4),
                "id": previous.get("id"),
                "label": f"Open Skydive {control} {self._tag}",
            }
            last = control
        params = {"document": self._document, "changes": [v.copy() for v in changed.values()]}
        doc, *ids = await self._call_photoshop(params)
        if (
            len(ids) != len(changed)
            or len(set(ids)) != len(ids)
            or self._document not in (None, doc)
            or any(layer["id"] not in (None, n) for layer, n in zip(changed.values(), ids))
        ):
            raise UserError("Photoshop 文档已改变，已停止")
        for layer, number in zip(changed.values(), ids):
            layer["id"] = number
        self._layers.update(changed)
        self._document = doc
        self._last = last
        return "Photoshop · " + "，".join(
            f"{_LABELS[key]} {layer['value']:+g}" for key, layer in changed.items()
        )
