"""
C4D AI Copilot — In-Process Cinema 4D Tools
All `c4d` document operations execute strictly on Cinema 4D's main thread via a
`c4d.SpecialEventAdd` + `MessageData` task queue, scoped 100% to the current Cinema 4D process.
"""

import base64
import contextlib
import io
import json
import math
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import traceback

try:
    import c4d
except ImportError:
    c4d = None

try:
    import maxon
except ImportError:
    maxon = None

PLUGIN_ID_COMMAND = 1063847
PLUGIN_ID_MESSAGE = 1063848
PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "c4d-ai-copilot-previews")

_MAIN_QUEUE = queue.Queue()

RENDER_ENGINE_NAMES = {
    0: "Standard",
    1023342: "Physical",
    1036219: "Redshift",
    1029525: "Octane",
    1029988: "Arnold",
    1030480: "Corona",
    1053272: "V-Ray",
    300001061: "Viewport Renderer",
}

# Cinema 4D object type registry (supports both built-in constants and MoGraph/plugin IDs)
_OBJECT_TYPE_IDS = {
    "cube": 5159,         # Ocube
    "sphere": 5160,       # Osphere
    "cylinder": 5170,     # Ocylinder
    "cone": 5162,         # Ocone
    "plane": 5168,        # Oplane
    "torus": 5176,        # Otorus
    "capsule": 5175,      # Ocapsule
    "disc": 5165,         # Odisc
    "tube": 5173,         # Otube
    "platonic": 5161,     # Oplatonic
    "figure": 5174,       # Ofigure
    "landscape": 5167,    # Olandscape
    "pyramid": 5164,      # Opyramid
    "oiltank": 5172,      # Ooiltank
    "null": 5140,         # Onull
    "camera": 5103,       # Ocamera
    "light": 5102,        # Olight
    "rs_light": 1036751,  # Redshift Light
    "rs_camera": 1057516, # Redshift Camera (2023+)
    "oct_light": 5102,    # Area Light + Octane LightTag (1029526)
    "octane_light": 5102,
    "oct_camera": 5103,   # Camera + Octane CameraTag (1029524)
    "octane_camera": 5103,
    "oct_sky": 5105,      # Sky + Octane Environment Tag (1029643)
    "octane_sky": 5105,
    "oct_daylight": 5102, # Infinite Light + Octane Daylight Tag (1029754)
    "octane_daylight": 5102,
    "floor": 5104,        # Ofloor
    "sky": 5105,          # Osky
    "background": 5122,   # Obackground
    "environment": 5106,  # Oenvironment
    "text": 5178,         # Osplinetext
    "motext": 1019268,    # MoGraph Text
    "spline_circle": 5181,
    "spline_rect": 5186,
    "spline_star": 5184,
    "spline_helix": 5182,
    "spline_arc": 5180,
    "subdivision": 1007455,  # Osds
    "extrude": 5116,         # Oextrude
    "lathe": 5109,           # Olathe
    "sweep": 5118,           # Osweep
    "loft": 5107,            # Oloft
    "boole": 1010865,        # Oboole
    "symmetry": 5142,        # Osymmetry
    "instance": 5126,        # Oinstance
    "array": 5110,           # Oarray
    "cloner": 1018544,       # MoGraph Cloner
    "matrix": 1018545,       # MoGraph Matrix
    "fracture": 1018791,     # MoGraph Fracture
    "voronoi": 1036557,      # Voronoi Fracture
    "effector_plain": 1021337,
    "effector_random": 1018643,
    "effector_step": 1018881,
    "effector_shader": 1018561,
    "effector_delay": 1019222,
    "effector_formula": 1018889,
    "effector_pushapart": 1037871,
}

_TAG_TYPE_IDS = {
    "phong": 5612,             # Tphong
    "compositing": 5637,       # Tcompositing
    "display": 5613,           # Tdisplay
    "protection": 5629,        # Tprotection
    "target": 5676,            # Ttargetexpression
    "look_at": 5676,
    "align_to_spline": 5699,   # Taligntospline
    "vibrating": 5698,         # Tvibrate
    "vibrate": 5698,
    "look_at_camera": 1001001,
    "redshift_object": 1036222,
    "octane_object": 1029603,
    "octane_camera": 1029524,
    "octane_light": 1029526,
    "octane_env": 1029643,
    "octane_daylight": 1029754,
    "simulation_rigid": 180000102,
    "simulation_collider": 180000102,
}

# Octane Plugin & Command IDs
ID_OCTANE_MATERIAL = 1029501
ID_OCTANE_IMAGE_TEXTURE = 1029508
ID_OCTANE_BLACKBODY_EMISSION = 1029641
ID_OCTANE_TEXTURE_EMISSION = 1029642
ID_OCTANE_LIGHT_TAG = 1029526
ID_OCTANE_CAMERA_TAG = 1029524
ID_OCTANE_ENV_TAG = 1029643
ID_OCTANE_DAYLIGHT_TAG = 1029754
ID_OCTANE_LIVE_VIEWER_WIN = 1029499   # Command: Live Viewer Window
ID_OCTANE_START_RENDER = 1033873      # Command: Start OctaneRender
ID_OCTANE_PAUSE_RENDER = 1033954      # Command: Pause OctaneRender
ID_OCTANE_STOP_RENDER = 1033955       # Command: Stop OctaneRender
ID_OCTANE_STOP_RESET = 1033956        # Command: Stop&Reset OctaneRender


def is_c4d_available():
    return c4d is not None


def _is_main_thread():
    if c4d is None:
        return threading.current_thread() is threading.main_thread()
    try:
        return bool(c4d.threading.GeIsMainThread())
    except Exception:
        return threading.current_thread() is threading.main_thread()


def pump_main_thread_queue():
    """Called on Cinema 4D's main thread by `MessageData.CoreMessage` / timer."""
    processed = 0
    while processed < 16:
        try:
            fn, args, kwargs, holder, done_evt = _MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
        try:
            holder["result"] = fn(*args, **kwargs)
        except Exception as exc:
            holder["error"] = exc
        finally:
            done_evt.set()
        processed += 1
    return processed


def _run_in_main_thread(fn, *args, timeout=120.0, **kwargs):
    """Safely dispatch a callable onto Cinema 4D's main thread."""
    if c4d is None:
        raise RuntimeError("当前未运行在 Cinema 4D 环境中。")
    if _is_main_thread():
        return fn(*args, **kwargs)
    holder = {}
    done_evt = threading.Event()
    _MAIN_QUEUE.put((fn, args, kwargs, holder, done_evt))
    try:
        c4d.SpecialEventAdd(PLUGIN_ID_MESSAGE)
    except Exception:
        pass
    if not done_evt.wait(timeout=timeout):
        raise TimeoutError(f"等待 Cinema 4D 主线程执行超时（>{timeout:.0f}s）。")
    if "error" in holder:
        raise holder["error"]
    return holder.get("result")


def _vec_list(v, ndigits=3):
    try:
        return [round(float(v.x), ndigits), round(float(v.y), ndigits), round(float(v.z), ndigits)]
    except Exception:
        return [0.0, 0.0, 0.0]


def _rot_deg_list(v, ndigits=2):
    try:
        return [
            round(math.degrees(float(v.x)), ndigits),
            round(math.degrees(float(v.y)), ndigits),
            round(math.degrees(float(v.z)), ndigits),
        ]
    except Exception:
        return [0.0, 0.0, 0.0]


def _to_vector(vals, default=(0.0, 0.0, 0.0)):
    if not isinstance(vals, (list, tuple)) or len(vals) < 3:
        return c4d.Vector(*default)
    return c4d.Vector(float(vals[0]), float(vals[1]), float(vals[2]))


def _to_rad_vector(vals):
    if not isinstance(vals, (list, tuple)) or len(vals) < 3:
        return c4d.Vector(0.0, 0.0, 0.0)
    return c4d.Vector(
        math.radians(float(vals[0])),
        math.radians(float(vals[1])),
        math.radians(float(vals[2])),
    )


def _iter_objects(doc):
    """Iteratively yield every BaseObject in `doc` in hierarchy order."""
    if doc is None:
        return
    stack = []
    cur = doc.GetFirstObject()
    while cur is not None:
        yield cur
        down = cur.GetDown()
        if down is not None:
            nxt = cur.GetNext()
            if nxt is not None:
                stack.append(nxt)
            cur = down
        else:
            cur = cur.GetNext()
            if cur is None and stack:
                cur = stack.pop()


def _find_object(doc, name):
    if not doc or not name:
        return None
    found = doc.SearchObject(name)
    if found is not None:
        return found
    lower = name.lower()
    for obj in _iter_objects(doc):
        if obj.GetName().lower() == lower:
            return obj
    return None


def _get_renderer_name(doc):
    try:
        rd = doc.GetActiveRenderData()
        if not rd:
            return "Standard"
        eid = int(rd[c4d.RDATA_RENDERENGINE])
        return RENDER_ENGINE_NAMES.get(eid, f"Engine({eid})")
    except Exception:
        return "Standard"


def _get_doc_filepath(doc):
    if doc is None:
        return ""
    dpath = doc.GetDocumentPath() or ""
    dname = doc.GetDocumentName() or ""
    if dpath and dname:
        return os.path.join(dpath, dname)
    return ""


def _format_c4d_version():
    if c4d is None:
        return ""
    try:
        ver = c4d.GetC4DVersion()
        major = ver // 1000
        minor = ver % 1000
        return f"Cinema 4D {major}.{minor:03d}"
    except Exception:
        return "Cinema 4D"


def get_current_doc_info():
    """Return lightweight metadata about the active Cinema 4D document."""
    if c4d is None:
        return {
            "docPath": "",
            "docName": "未连接 Cinema 4D",
            "c4dVersion": "",
            "renderer": "",
            "objectCount": 0,
        }

    def _query():
        doc = c4d.documents.GetActiveDocument()
        if doc is None:
            return {
                "docPath": "",
                "docName": "Untitled.c4d",
                "c4dVersion": _format_c4d_version(),
                "renderer": "Standard",
                "objectCount": 0,
            }
        full_path = _get_doc_filepath(doc)
        name = doc.GetDocumentName() or "Untitled.c4d"
        count = sum(1 for _ in _iter_objects(doc))
        return {
            "docPath": full_path,
            "docName": name,
            "c4dVersion": _format_c4d_version(),
            "renderer": _get_renderer_name(doc),
            "objectCount": count,
        }

    try:
        return _run_in_main_thread(_query, timeout=5.0)
    except Exception:
        return {
            "docPath": "",
            "docName": "Untitled.c4d",
            "c4dVersion": _format_c4d_version(),
            "renderer": "",
            "objectCount": 0,
        }


# ---------------------------------------------------------------------------
# Tool 1: scene_overview
# ---------------------------------------------------------------------------
def _tool_scene_overview(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    include_all = bool(args.get("include_all_objects", True))
    limit = max(1, min(int(args.get("limit", 150) or 150), 500))

    rd = doc.GetActiveRenderData()
    fps = int(doc.GetFps() or 30)
    cur_frame = int(doc.GetTime().GetFrame(fps))
    min_frame = int(doc.GetMinTime().GetFrame(fps))
    max_frame = int(doc.GetMaxTime().GetFrame(fps))

    bd = doc.GetActiveBaseDraw()
    cam = bd.GetSceneCamera(doc) if bd else None
    active_cam = cam.GetName() if cam else ""

    selected = [o.GetName() for o in (doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_CHILDREN) or [])]

    objects = []
    total_objs = 0
    for obj in _iter_objects(doc):
        total_objs += 1
        if include_all and len(objects) < limit:
            parent = obj.GetUp()
            mats = []
            tag = obj.GetFirstTag()
            while tag is not None:
                if tag.CheckType(c4d.Ttexture):
                    m = tag.GetMaterial()
                    if m:
                        mats.append(m.GetName())
                tag = tag.GetNext()
            objects.append({
                "name": obj.GetName(),
                "type": obj.GetTypeName(),
                "typeId": obj.GetType(),
                "parent": parent.GetName() if parent else "",
                "position": _vec_list(obj.GetRelPos()),
                "rotation_deg": _rot_deg_list(obj.GetRelRot()),
                "scale": _vec_list(obj.GetRelScale()),
                "materials": mats,
            })

    materials = []
    mat = doc.GetFirstMaterial()
    while mat is not None and len(materials) < 120:
        materials.append({
            "name": mat.GetName(),
            "type": mat.GetTypeName(),
            "typeId": mat.GetType(),
        })
        mat = mat.GetNext()

    takes = []
    try:
        td = doc.GetTakeData()
        if td:
            main_take = td.GetMainTake()
            if main_take:
                stack = [main_take]
                while stack and len(takes) < 40:
                    tk = stack.pop(0)
                    takes.append(tk.GetName())
                    ch = tk.GetDown()
                    while ch is not None:
                        stack.append(ch)
                        ch = ch.GetNext()
    except Exception:
        pass

    return {
        "ok": True,
        "c4dVersion": _format_c4d_version(),
        "docName": doc.GetDocumentName() or "Untitled.c4d",
        "docPath": _get_doc_filepath(doc),
        "renderer": _get_renderer_name(doc),
        "resolution": [int(rd[c4d.RDATA_XRES]), int(rd[c4d.RDATA_YRES])] if rd else [1280, 720],
        "fps": fps,
        "frameRange": [min_frame, max_frame],
        "currentFrame": cur_frame,
        "activeCamera": active_cam,
        "selectedObjects": selected,
        "totalObjects": total_objs,
        "objects": objects,
        "materials": materials,
        "takes": takes,
    }


# ---------------------------------------------------------------------------
# Tool 2: get_object_info
# ---------------------------------------------------------------------------
def _tool_get_object_info(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    names = args.get("names") or []
    targets = []
    missing = []
    if names:
        for nm in names:
            obj = _find_object(doc, str(nm))
            if obj:
                targets.append(obj)
            else:
                missing.append(str(nm))
    else:
        targets = list(doc.GetActiveObjects(c4d.GETACTIVEOBJECTFLAGS_CHILDREN) or [])

    items = []
    for obj in targets[:40]:
        tags = []
        mats = []
        t = obj.GetFirstTag()
        while t is not None:
            tags.append({"name": t.GetName(), "type": t.GetTypeName(), "typeId": t.GetType()})
            if t.CheckType(c4d.Ttexture):
                m = t.GetMaterial()
                if m:
                    mats.append(m.GetName())
            t = t.GetNext()

        children = []
        ch = obj.GetDown()
        while ch is not None:
            children.append(ch.GetName())
            ch = ch.GetNext()

        tracks = []
        for tr in (obj.GetCTracks() or []):
            curve = tr.GetCurve()
            tracks.append({
                "name": tr.GetName(),
                "keyCount": curve.GetKeyCount() if curve else 0,
            })

        mg = obj.GetMg()
        entry = {
            "name": obj.GetName(),
            "type": obj.GetTypeName(),
            "typeId": obj.GetType(),
            "parent": obj.GetUp().GetName() if obj.GetUp() else "",
            "children": children,
            "position": _vec_list(obj.GetRelPos()),
            "globalPosition": _vec_list(mg.off),
            "rotation_deg": _rot_deg_list(obj.GetRelRot()),
            "scale": _vec_list(obj.GetRelScale()),
            "bboxRadius": _vec_list(obj.GetRad()),
            "editorMode": obj.GetEditorMode(),
            "renderMode": obj.GetRenderMode(),
            "tags": tags,
            "materials": mats,
            "animationTracks": tracks,
        }
        if isinstance(obj, c4d.PolygonObject):
            entry["pointCount"] = obj.GetPointCount()
            entry["polygonCount"] = obj.GetPolygonCount()
        items.append(entry)

    return {"ok": True, "objects": items, "missing": missing}


# ---------------------------------------------------------------------------
# Tool 3: create_objects
# ---------------------------------------------------------------------------
def _apply_object_initial_params(obj, spec):
    otype = str(spec.get("type") or "").lower().strip()
    if "size" in spec and spec["size"] is not None:
        sz = spec["size"]
        if isinstance(sz, (list, tuple)) and len(sz) >= 3:
            try:
                obj[c4d.PRIM_CUBE_LEN] = _to_vector(sz)
            except Exception:
                pass
        elif isinstance(sz, (int, float)):
            val = float(sz)
            for pid in ("PRIM_CUBE_LEN", "PRIM_PLANE_WIDTH", "PRIM_PLANE_HEIGHT"):
                if hasattr(c4d, pid):
                    try:
                        if pid == "PRIM_CUBE_LEN":
                            obj[getattr(c4d, pid)] = c4d.Vector(val, val, val)
                        else:
                            obj[getattr(c4d, pid)] = val
                    except Exception:
                        pass

    if "radius" in spec and spec["radius"] is not None:
        r = float(spec["radius"])
        for pid in ("PRIM_SPHERE_RAD", "PRIM_CYLINDER_RADIUS", "PRIM_CONE_BRAD", "PRIM_TORUS_OUTERRAD", "PRIM_DISC_ORAD", "PRIM_CIRCLE_RADIUS"):
            if hasattr(c4d, pid):
                try:
                    obj[getattr(c4d, pid)] = r
                except Exception:
                    pass

    if "height" in spec and spec["height"] is not None:
        h = float(spec["height"])
        for pid in ("PRIM_CYLINDER_HEIGHT", "PRIM_CONE_HEIGHT", "PRIM_CAPSULE_HEIGHT", "PRIM_TUBE_HEIGHT"):
            if hasattr(c4d, pid):
                try:
                    obj[getattr(c4d, pid)] = h
                except Exception:
                    pass

    if "segments" in spec and spec["segments"] is not None:
        seg = int(spec["segments"])
        for pid in ("PRIM_SPHERE_SUB", "PRIM_CYLINDER_SEG", "PRIM_TORUS_SEG"):
            if hasattr(c4d, pid):
                try:
                    obj[getattr(c4d, pid)] = seg
                except Exception:
                    pass

    if otype in ("light", "oct_light", "octane_light"):
        lt_map = {"omni": 0, "point": 0, "spot": 1, "infinite": 3, "sun": 3, "area": 8}
        if spec.get("light_type"):
            lt_val = lt_map.get(str(spec["light_type"]).lower(), 8)
            try:
                obj[c4d.LIGHT_TYPE] = lt_val
            except Exception:
                pass
        elif otype in ("oct_light", "octane_light"):
            try:
                obj[c4d.LIGHT_TYPE] = 8  # Area Light
            except Exception:
                pass
        if spec.get("color") and len(spec["color"]) >= 3:
            try:
                obj[c4d.LIGHT_COLOR] = _to_vector(spec["color"])
            except Exception:
                pass
        if spec.get("intensity") is not None:
            try:
                obj[c4d.LIGHT_BRIGHTNESS] = float(spec["intensity"])
            except Exception:
                pass

    if otype in ("oct_daylight", "octane_daylight"):
        try:
            obj[c4d.LIGHT_TYPE] = 3  # Infinite Light
        except Exception:
            pass

    if otype in ("camera", "oct_camera", "octane_camera"):
        if spec.get("focal_length") is not None:
            try:
                obj[c4d.CAMERA_FOCUS] = float(spec["focal_length"])
            except Exception:
                pass

    if otype in ("text", "motext") and spec.get("text"):
        txt = str(spec["text"])
        for pid in ("PRIM_TEXT_TEXT",):
            if hasattr(c4d, pid):
                try:
                    obj[getattr(c4d, pid)] = txt
                except Exception:
                    pass


def _tool_create_objects(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    specs = args.get("objects") or []
    if not specs:
        return {"ok": False, "error": "请提供至少一个待创建对象规格 `objects`。"}

    created = []
    errors = []

    doc.StartUndo()
    try:
        for spec in specs:
            raw_type = str(spec.get("type") or "cube").lower().strip()
            type_id = _OBJECT_TYPE_IDS.get(raw_type)
            if type_id is None and raw_type.isdigit():
                type_id = int(raw_type)
            if type_id is None:
                errors.append(f"未知对象类型: {raw_type}")
                continue

            obj = c4d.BaseObject(type_id)
            if obj is None:
                errors.append(f"无法实例化对象类型 {raw_type} (ID={type_id})，可能缺少对应插件。")
                continue

            if spec.get("name"):
                obj.SetName(str(spec["name"]))
            if spec.get("position") is not None:
                obj.SetRelPos(_to_vector(spec["position"]))
            if spec.get("rotation_deg") is not None:
                obj.SetRelRot(_to_rad_vector(spec["rotation_deg"]))
            if spec.get("scale") is not None:
                obj.SetRelScale(_to_vector(spec["scale"], (1.0, 1.0, 1.0)))

            _apply_object_initial_params(obj, spec)

            parent_obj = _find_object(doc, spec.get("parent")) if spec.get("parent") else None
            doc.InsertObject(obj, parent=parent_obj)
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, obj)

            # Add default Phong tag to primitives for clean shading
            if raw_type in ("sphere", "cylinder", "cone", "torus", "capsule", "tube", "landscape"):
                phong = c4d.BaseTag(c4d.Tphong)
                if phong:
                    obj.InsertTag(phong)

            # Attach Octane helper tags for Octane object shortcuts
            if raw_type in ("oct_light", "octane_light"):
                oct_tag = c4d.BaseTag(ID_OCTANE_LIGHT_TAG)
                if oct_tag:
                    if spec.get("intensity") is not None:
                        for attr in ("LIGHTTAG_POWER",):
                            if hasattr(c4d, attr):
                                try:
                                    oct_tag[getattr(c4d, attr)] = float(spec["intensity"])
                                except Exception:
                                    pass
                    if spec.get("temperature") is not None:
                        for attr in ("LIGHTTAG_TEMPERATURE",):
                            if hasattr(c4d, attr):
                                try:
                                    oct_tag[getattr(c4d, attr)] = float(spec["temperature"])
                                except Exception:
                                    pass
                    obj.InsertTag(oct_tag)
            elif raw_type in ("oct_camera", "octane_camera"):
                oct_tag = c4d.BaseTag(ID_OCTANE_CAMERA_TAG)
                if oct_tag:
                    obj.InsertTag(oct_tag)
            elif raw_type in ("oct_sky", "octane_sky"):
                oct_tag = c4d.BaseTag(ID_OCTANE_ENV_TAG)
                if oct_tag:
                    obj.InsertTag(oct_tag)
            elif raw_type in ("oct_daylight", "octane_daylight"):
                oct_tag = c4d.BaseTag(ID_OCTANE_DAYLIGHT_TAG)
                if oct_tag:
                    obj.InsertTag(oct_tag)

            created.append({
                "name": obj.GetName(),
                "type": obj.GetTypeName(),
                "position": _vec_list(obj.GetRelPos()),
            })
    finally:
        doc.EndUndo()
        c4d.EventAdd()

    return {"ok": len(created) > 0 or not errors, "created": created, "errors": errors}


# ---------------------------------------------------------------------------
# Tool 4: modify_objects
# ---------------------------------------------------------------------------
def _tool_modify_objects(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    updates = args.get("updates") or []
    modified = []
    missing = []

    doc.StartUndo()
    try:
        for upd in updates:
            name = str(upd.get("name") or "")
            obj = _find_object(doc, name)
            if obj is None:
                missing.append(name)
                continue

            doc.AddUndo(c4d.UNDOTYPE_CHANGE, obj)
            if upd.get("new_name"):
                obj.SetName(str(upd["new_name"]))
            if upd.get("position") is not None:
                obj.SetRelPos(_to_vector(upd["position"]))
            if upd.get("rotation_deg") is not None:
                obj.SetRelRot(_to_rad_vector(upd["rotation_deg"]))
            if upd.get("scale") is not None:
                obj.SetRelScale(_to_vector(upd["scale"], (1.0, 1.0, 1.0)))

            if "editor_visible" in upd:
                obj.SetEditorMode(c4d.MODE_ON if upd["editor_visible"] else c4d.MODE_OFF)
            if "render_visible" in upd:
                obj.SetRenderMode(c4d.MODE_ON if upd["render_visible"] else c4d.MODE_OFF)

            if "parent" in upd:
                p_name = upd.get("parent")
                if p_name:
                    p_obj = _find_object(doc, str(p_name))
                    if p_obj and p_obj != obj:
                        obj.Remove()
                        obj.InsertUnder(p_obj)
                else:
                    obj.Remove()
                    doc.InsertObject(obj)

            if upd.get("add_tag"):
                tag_key = str(upd["add_tag"]).lower().strip()
                tid = _TAG_TYPE_IDS.get(tag_key)
                if tid is None and tag_key.isdigit():
                    tid = int(tag_key)
                if tid:
                    tag = c4d.BaseTag(tid)
                    if tag:
                        obj.InsertTag(tag)

            if isinstance(upd.get("params"), dict):
                for k, v in upd["params"].items():
                    cid = getattr(c4d, k, None) if isinstance(k, str) else k
                    if cid is not None:
                        try:
                            if isinstance(v, (list, tuple)) and len(v) == 3:
                                obj[cid] = _to_vector(v)
                            else:
                                obj[cid] = v
                        except Exception:
                            pass

            modified.append(obj.GetName())
    finally:
        doc.EndUndo()
        c4d.EventAdd()

    return {"ok": True, "modified": modified, "missing": missing}


# ---------------------------------------------------------------------------
# Tool 5: delete_objects
# ---------------------------------------------------------------------------
def _tool_delete_objects(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    names = args.get("names") or []
    deleted = []
    missing = []

    doc.StartUndo()
    try:
        for nm in names:
            obj = _find_object(doc, str(nm))
            if obj is None:
                missing.append(str(nm))
                continue
            doc.AddUndo(c4d.UNDOTYPE_DELETEOBJ, obj)
            obj.Remove()
            deleted.append(str(nm))
    finally:
        doc.EndUndo()
        c4d.EventAdd()

    return {"ok": True, "deleted": deleted, "missing": missing}


# ---------------------------------------------------------------------------
# Tool 6: manage_materials (Standard + Redshift Node Material support)
# ---------------------------------------------------------------------------
def _try_setup_redshift_material(doc, name, args):
    """Attempt to create & configure a Redshift Standard Node Material if Redshift & maxon are available."""
    if maxon is None:
        return None
    try:
        rs_space_id = maxon.Id("com.redshift3d.redshift4c4d.class.nodespace")
        mat = c4d.BaseMaterial(c4d.Mmaterial)
        node_mat = mat.GetNodeMaterialReference()
        if not node_mat:
            return None
        graph = node_mat.CreateDefaultGraph(rs_space_id)
        if graph.IsNullValue():
            return None
        mat.SetName(name)
        doc.InsertMaterial(mat)
        doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, mat)

        with graph.BeginTransaction() as tx:
            root = graph.GetViewRoot()
            std_node = None
            for node in root.GetInnerNodes(maxon.NODE_KIND.NODE, False):
                aid = str(node.GetValue("net.maxon.node.attribute.assetid") or "")
                if "standardmaterial" in aid.lower() or "material" in aid.lower():
                    std_node = node
                    break

            if std_node is not None:
                inputs = std_node.GetInputs()

                def _set_port(port_suffix, val):
                    for p in inputs.GetChildren():
                        if str(p.GetId()).endswith(port_suffix):
                            p.SetDefaultValue(val)
                            return True
                    return False

                if args.get("base_color") and len(args["base_color"]) >= 3:
                    c = args["base_color"]
                    _set_port("base_color", maxon.Color(float(c[0]), float(c[1]), float(c[2])))
                if args.get("metallic") is not None:
                    _set_port("metalness", float(args["metallic"]))
                if args.get("roughness") is not None:
                    _set_port("refl_roughness", float(args["roughness"]))
                if args.get("ior") is not None:
                    _set_port("refl_ior", float(args["ior"]))
                if args.get("transparency") is not None:
                    _set_port("refr_weight", float(args["transparency"]))
                if args.get("emission_color") and len(args["emission_color"]) >= 3:
                    ec = args["emission_color"]
                    _set_port("emission_color", maxon.Color(float(ec[0]), float(ec[1]), float(ec[2])))
                if args.get("emission_strength") is not None:
                    _set_port("emission_weight", float(args["emission_strength"]))
            tx.Commit()
        return mat
    except Exception:
        return None


def _try_setup_octane_material(doc, name, args):
    """Attempt to create & configure an Octane Universal PBR Material if Octane Render is installed."""
    try:
        mat = c4d.BaseMaterial(ID_OCTANE_MATERIAL)
        if mat is None:
            return None
        mat.SetName(name)

        # Prefer Universal Material (type 2516) when available for full PBR workflow
        mat_type_id = getattr(c4d, "OCT_MATERIAL_TYPE", 2500)
        univ_val = getattr(c4d, "MAT_TYPE_UNIVERSAL", 2516)
        try:
            mat[mat_type_id] = univ_val
        except Exception:
            pass

        doc.InsertMaterial(mat)
        doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, mat)

        def _set_first_attr(attr_names, value):
            for aname in attr_names:
                pid = getattr(c4d, aname, None)
                if pid is not None:
                    try:
                        mat[pid] = value
                        return True
                    except Exception:
                        pass
            return False

        def _make_oct_img_shader(fpath, is_data=False):
            if not fpath or not os.path.isfile(str(fpath)):
                return None
            sh = c4d.BaseShader(ID_OCTANE_IMAGE_TEXTURE)
            if sh is None:
                return None
            file_param = getattr(c4d, "IMAGETEXTURE_FILE", None)
            if file_param is not None:
                try:
                    sh[file_param] = str(fpath)
                except Exception:
                    pass
            if is_data:
                # Set linear / float mode for roughness, metallic, normal, bump maps
                gamma_param = getattr(c4d, "IMAGETEXTURE_GAMMA", None)
                if gamma_param is not None:
                    try:
                        sh[gamma_param] = 1.0
                    except Exception:
                        pass
                mode_param = getattr(c4d, "IMAGETEXTURE_MODE", None)
                if mode_param is not None:
                    try:
                        sh[mode_param] = 1  # Float / Greyscale
                    except Exception:
                        pass
            mat.InsertShader(sh)
            return sh

        if args.get("base_color") and len(args["base_color"]) >= 3:
            _set_first_attr(
                ("OCT_MATERIAL_DIFFUSE_COLOR", "OCT_MAT_UNIVERSAL_ALBEDO_COLOR"),
                _to_vector(args["base_color"]),
            )

        if args.get("image_path") and os.path.isfile(str(args["image_path"])):
            sh = _make_oct_img_shader(args["image_path"], is_data=False)
            if sh is not None:
                _set_first_attr(("OCT_MATERIAL_DIFFUSE_LINK", "OCT_MAT_UNIVERSAL_ALBEDO_LINK"), sh)

        if args.get("metallic_map") and os.path.isfile(str(args["metallic_map"])):
            sh = _make_oct_img_shader(args["metallic_map"], is_data=True)
            if sh is not None:
                _set_first_attr(("OCT_MAT_UNIVERSAL_METALLIC_LINK", "OCT_MATERIAL_METALLIC_LINK"), sh)
        elif args.get("metallic") is not None:
            mval = max(0.0, min(1.0, float(args["metallic"])))
            _set_first_attr(("OCT_MAT_UNIVERSAL_METALLIC_FLOAT", "OCT_MATERIAL_METALLIC_FLOAT"), mval)

        if args.get("roughness_map") and os.path.isfile(str(args["roughness_map"])):
            sh = _make_oct_img_shader(args["roughness_map"], is_data=True)
            if sh is not None:
                _set_first_attr(("OCT_MATERIAL_ROUGHNESS_LINK", "OCT_MAT_SPECULAR_ROUGHNESS_LINK"), sh)
        elif args.get("roughness") is not None:
            rval = max(0.0, min(1.0, float(args["roughness"])))
            _set_first_attr(("OCT_MATERIAL_ROUGHNESS_FLOAT", "OCT_MAT_SPECULAR_ROUGHNESS_FLOAT"), rval)

        if args.get("normal_map") and os.path.isfile(str(args["normal_map"])):
            sh = _make_oct_img_shader(args["normal_map"], is_data=False)
            if sh is not None:
                # Normal map uses RGB (mode 0) with gamma 1.0
                gamma_param = getattr(c4d, "IMAGETEXTURE_GAMMA", None)
                if gamma_param is not None:
                    try:
                        sh[gamma_param] = 1.0
                    except Exception:
                        pass
                _set_first_attr(("OCT_MATERIAL_NORMAL_LINK",), sh)

        if args.get("bump_map") and os.path.isfile(str(args["bump_map"])):
            sh = _make_oct_img_shader(args["bump_map"], is_data=True)
            if sh is not None:
                _set_first_attr(("OCT_MATERIAL_BUMP_LINK",), sh)

        if args.get("ior") is not None:
            _set_first_attr(("OCT_MATERIAL_INDEX", "OCT_MAT_UNIVERSAL_DIELECTRIC_IOR"), float(args["ior"]))

        if args.get("transparency") is not None and float(args["transparency"]) > 0.0:
            tval = max(0.0, min(1.0, float(args["transparency"])))
            _set_first_attr(("OCT_MATERIAL_TRANSMISSION_FLOAT",), tval)
            if args.get("base_color") and len(args["base_color"]) >= 3:
                _set_first_attr(("OCT_MATERIAL_TRANSMISSION_COLOR",), _to_vector(args["base_color"]))

        if args.get("emission_strength") is not None and float(args["emission_strength"]) > 0.0:
            em = c4d.BaseShader(ID_OCTANE_TEXTURE_EMISSION) or c4d.BaseShader(ID_OCTANE_BLACKBODY_EMISSION)
            if em is not None:
                for p_attr in ("TEXEMISSION_POWER", "BBEMISSION_POWER"):
                    pid = getattr(c4d, p_attr, None)
                    if pid is not None:
                        try:
                            em[pid] = float(args["emission_strength"])
                        except Exception:
                            pass
                mat.InsertShader(em)
                _set_first_attr(("OCT_MATERIAL_EMISSION",), em)

        return mat
    except Exception:
        return None


def _tool_manage_materials(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    name = str(args.get("name") or "AI_Material").strip()
    mat_type = str(args.get("type") or "auto").lower().strip()
    renderer = _get_renderer_name(doc)

    doc.StartUndo()
    try:
        mat = doc.SearchMaterial(name)
        created_new = False
        used_engine = "Standard"

        if mat is None:
            want_oct = (mat_type == "octane") or (mat_type == "auto" and renderer == "Octane")
            want_rs = (mat_type == "redshift") or (mat_type == "auto" and renderer == "Redshift")

            if want_oct:
                mat = _try_setup_octane_material(doc, name, args)
                if mat is not None:
                    created_new = True
                    used_engine = "Octane"
            elif want_rs:
                mat = _try_setup_redshift_material(doc, name, args)
                if mat is not None:
                    created_new = True
                    used_engine = "Redshift"

            if mat is None:
                mat = c4d.BaseMaterial(c4d.Mmaterial)
                mat.SetName(name)
                doc.InsertMaterial(mat)
                doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, mat)
                created_new = True
                used_engine = "Standard"
        else:
            doc.AddUndo(c4d.UNDOTYPE_CHANGE, mat)
            if mat.GetType() == ID_OCTANE_MATERIAL:
                used_engine = "Octane"

        if used_engine == "Standard":
            if args.get("base_color") and len(args["base_color"]) >= 3:
                mat[c4d.MATERIAL_USE_COLOR] = True
                mat[c4d.MATERIAL_COLOR_COLOR] = _to_vector(args["base_color"])

            if args.get("image_path") and os.path.isfile(str(args["image_path"])):
                mat[c4d.MATERIAL_USE_COLOR] = True
                sh = c4d.BaseShader(c4d.Xbitmap)
                sh[c4d.BITMAPSHADER_FILENAME] = str(args["image_path"])
                mat.InsertShader(sh)
                mat[c4d.MATERIAL_COLOR_SHADER] = sh

            if args.get("normal_map") and os.path.isfile(str(args["normal_map"])):
                mat[c4d.MATERIAL_USE_NORMAL] = True
                sh = c4d.BaseShader(c4d.Xbitmap)
                sh[c4d.BITMAPSHADER_FILENAME] = str(args["normal_map"])
                mat.InsertShader(sh)
                mat[c4d.MATERIAL_NORMAL_SHADER] = sh

            if args.get("bump_map") and os.path.isfile(str(args["bump_map"])):
                mat[c4d.MATERIAL_USE_BUMP] = True
                sh = c4d.BaseShader(c4d.Xbitmap)
                sh[c4d.BITMAPSHADER_FILENAME] = str(args["bump_map"])
                mat.InsertShader(sh)
                mat[c4d.MATERIAL_BUMP_SHADER] = sh

            if args.get("roughness") is not None or args.get("metallic") is not None:
                mat[c4d.MATERIAL_USE_REFLECTION] = True
                try:
                    layer = mat.GetReflectionLayerIndex(0)
                    if layer:
                        did = layer.GetDataID()
                        if args.get("roughness") is not None:
                            mat[did + c4d.REFLECTION_LAYER_MAIN_VALUE_ROUGHNESS] = max(0.0, min(1.0, float(args["roughness"])))
                        if args.get("metallic") is not None:
                            mat[did + c4d.REFLECTION_LAYER_MAIN_VALUE_REFLECTION] = max(0.0, min(1.0, float(args["metallic"])))
                except Exception:
                    pass

            if args.get("transparency") is not None and float(args["transparency"]) > 0.0:
                mat[c4d.MATERIAL_USE_TRANSPARENCY] = True
                mat[c4d.MATERIAL_TRANSPARENCY_BRIGHTNESS] = max(0.0, min(1.0, float(args["transparency"])))
                if args.get("ior") is not None:
                    mat[c4d.MATERIAL_TRANSPARENCY_REFRACTION] = float(args["ior"])

            if args.get("emission_strength") is not None and float(args["emission_strength"]) > 0.0:
                mat[c4d.MATERIAL_USE_LUMINANCE] = True
                mat[c4d.MATERIAL_LUMINANCE_BRIGHTNESS] = float(args["emission_strength"])
                if args.get("emission_color") and len(args["emission_color"]) >= 3:
                    mat[c4d.MATERIAL_LUMINANCE_COLOR] = _to_vector(args["emission_color"])

        assigned = []
        missing_objs = []
        for obj_name in (args.get("assign_to") or []):
            obj = _find_object(doc, str(obj_name))
            if obj is None:
                missing_objs.append(str(obj_name))
                continue
            doc.AddUndo(c4d.UNDOTYPE_CHANGE, obj)
            tex_tag = obj.GetTag(c4d.Ttexture)
            if tex_tag is None:
                tex_tag = c4d.TextureTag()
                obj.InsertTag(tex_tag)
            tex_tag.SetMaterial(mat)
            assigned.append(obj.GetName())
    finally:
        doc.EndUndo()
        c4d.EventAdd()

    return {
        "ok": True,
        "material": mat.GetName(),
        "engine": used_engine,
        "created": created_new,
        "assignedTo": assigned,
        "missingObjects": missing_objs,
    }


# ---------------------------------------------------------------------------
# Tool 7: manage_mograph
# ---------------------------------------------------------------------------
def _tool_manage_mograph(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    cloner_name = str(args.get("cloner_name") or "").strip()
    cloner = _find_object(doc, cloner_name) if cloner_name else None

    doc.StartUndo()
    try:
        if cloner is None:
            cloner = c4d.BaseObject(1018544)  # MoGraph Cloner
            if cloner is None:
                return {"ok": False, "error": "无法创建 MoGraph Cloner（当前版本可能不含 MoGraph 模块）。"}
            cloner.SetName(cloner_name or "Cloner")
            doc.InsertObject(cloner)
            doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, cloner)
        else:
            doc.AddUndo(c4d.UNDOTYPE_CHANGE, cloner)

        mode_map = {"object": 0, "linear": 1, "radial": 2, "grid": 3, "honeycomb": 4}
        if args.get("mode"):
            mval = mode_map.get(str(args["mode"]).lower())
            if mval is not None:
                try:
                    cloner[c4d.ID_MG_MOTIONGENERATOR_MODE] = mval
                except Exception:
                    pass

        if args.get("count") is not None:
            cnt = args["count"]
            try:
                if isinstance(cnt, (list, tuple)) and len(cnt) >= 3:
                    cloner[c4d.MG_GRID_RESOLUTION] = _to_vector(cnt)
                else:
                    cloner[c4d.MG_LINEAR_COUNT] = int(cnt)
                    cloner[c4d.MG_POLAR_COUNT] = int(cnt)
            except Exception:
                pass

        if args.get("size") is not None and isinstance(args["size"], (list, tuple)) and len(args["size"]) >= 3:
            try:
                cloner[c4d.MG_GRID_SIZE] = _to_vector(args["size"])
            except Exception:
                pass

        if args.get("radius") is not None:
            try:
                cloner[c4d.MG_POLAR_RADIUS] = float(args["radius"])
            except Exception:
                pass

        attached_effectors = []
        eff_specs = args.get("effectors") or []
        if eff_specs:
            eff_list = cloner[c4d.ID_MG_MOTIONGENERATOR_EFFECTORLIST]
            if eff_list is None:
                eff_list = c4d.InExcludeData()
            for es in eff_specs:
                ekey = str(es.get("type") or "plain").lower().strip()
                if not ekey.startswith("effector_"):
                    ekey = f"effector_{ekey}"
                eid = _OBJECT_TYPE_IDS.get(ekey)
                if not eid:
                    continue
                ename = es.get("name") or ekey.replace("effector_", "").title() + "_Effector"
                eff = _find_object(doc, ename)
                if eff is None:
                    eff = c4d.BaseObject(eid)
                    if eff is None:
                        continue
                    eff.SetName(ename)
                    doc.InsertObject(eff)
                    doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, eff)
                if es.get("strength") is not None:
                    try:
                        eff[c4d.ID_MG_BASEEFFECTOR_STRENGTH] = float(es["strength"])
                    except Exception:
                        pass
                if es.get("position") is not None:
                    try:
                        eff[c4d.ID_MG_BASEEFFECTOR_POSITION_ACTIVE] = True
                        eff[c4d.ID_MG_BASEEFFECTOR_POSITION] = _to_vector(es["position"])
                    except Exception:
                        pass
                if es.get("rotation_deg") is not None:
                    try:
                        eff[c4d.ID_MG_BASEEFFECTOR_ROTATION_ACTIVE] = True
                        eff[c4d.ID_MG_BASEEFFECTOR_ROTATION] = _to_rad_vector(es["rotation_deg"])
                    except Exception:
                        pass
                if es.get("scale") is not None:
                    try:
                        eff[c4d.ID_MG_BASEEFFECTOR_SCALE_ACTIVE] = True
                        eff[c4d.ID_MG_BASEEFFECTOR_SCALE] = _to_vector(es["scale"])
                    except Exception:
                        pass
                eff_list.InsertObject(eff, 1)
                attached_effectors.append(eff.GetName())
            cloner[c4d.ID_MG_MOTIONGENERATOR_EFFECTORLIST] = eff_list
    finally:
        doc.EndUndo()
        c4d.EventAdd()

    return {
        "ok": True,
        "cloner": cloner.GetName(),
        "attachedEffectors": attached_effectors,
    }


# ---------------------------------------------------------------------------
# Tool 8: run_python (Main Thread + Undo + Auto-Rollback on Error)
# ---------------------------------------------------------------------------
def _tool_run_python(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    code = str(args.get("code") or "")
    if not code.strip():
        return {"ok": False, "error": "Python 代码不能为空。"}

    rollback = bool(args.get("rollback_on_error", True))
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()

    ns = {
        "__name__": "__main__",
        "c4d": c4d,
        "doc": doc,
        "op": doc.GetActiveObject(),
        "maxon": maxon,
        "math": math,
        "os": os,
        "result": None,
    }

    doc.StartUndo()
    undo_closed = False
    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            exec(compile(code, "<c4d_ai_copilot>", "exec"), ns, ns)
        doc.EndUndo()
        undo_closed = True
        c4d.EventAdd()
        res_val = ns.get("result")
        try:
            json.dumps(res_val, ensure_ascii=False)
        except TypeError:
            res_val = repr(res_val)
        return {
            "ok": True,
            "stdout": stdout_buf.getvalue()[:4000],
            "stderr": stderr_buf.getvalue()[:2000],
            "result": res_val,
        }
    except Exception as exc:
        if not undo_closed:
            try:
                doc.EndUndo()
            except Exception:
                pass
        rolled_back = False
        if rollback:
            try:
                doc.DoUndo()
                c4d.EventAdd()
                rolled_back = True
            except Exception:
                pass
        return {
            "ok": False,
            "error": str(exc),
            "traceback": traceback.format_exc()[-2500:],
            "stdout": stdout_buf.getvalue()[:2000],
            "stderr": stderr_buf.getvalue()[:2000],
            "rolledBack": rolled_back,
        }


# ---------------------------------------------------------------------------
# Tool 9: render_preview (Octane Live Viewer / Viewport Hardware / Active Renderer)
# ---------------------------------------------------------------------------
def _capture_octane_live_viewer(max_width=1024):
    """On Windows, capture this Cinema 4D PID's Octane Live Viewer window directly as JPEG."""
    if sys.platform != "win32":
        return {"ok": False, "error": "Octane Live Viewer 窗口直抓目前仅支持 Windows。"}

    os.makedirs(PREVIEW_DIR, exist_ok=True)
    fname = f"octane_lv_{int(time.time() * 1000)}.jpg"
    out_path = os.path.join(PREVIEW_DIR, fname)
    target_pid = os.getpid()
    escaped_out = out_path.replace("'", "''")

    ps_script = f"""
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public class WinLV {{
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr hWndParent, EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern bool ClientToScreen(IntPtr hWnd, ref POINT lpPoint);
    [StructLayout(LayoutKind.Sequential)] public struct RECT {{ public int Left, Top, Right, Bottom; }}
    [StructLayout(LayoutKind.Sequential)] public struct POINT {{ public int X, Y; }}

    public static IntPtr FindLiveViewer(uint pid) {{
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, l) => {{
            if (!IsWindowVisible(h)) return true;
            uint wpid = 0;
            GetWindowThreadProcessId(h, out wpid);
            if (wpid != pid) return true;
            var sb = new StringBuilder(256);
            GetWindowText(h, sb, 256);
            string title = sb.ToString();
            if (title.IndexOf("Live Viewer", StringComparison.OrdinalIgnoreCase) >= 0 ||
                title.IndexOf("OctaneLive", StringComparison.OrdinalIgnoreCase) >= 0) {{
                found = h;
                return false;
            }}
            EnumChildWindows(h, (ch, cl) => {{
                if (!IsWindowVisible(ch)) return true;
                var csb = new StringBuilder(256);
                GetWindowText(ch, csb, 256);
                string ct = csb.ToString();
                if (ct.IndexOf("Live Viewer", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    ct.IndexOf("OctaneLive", StringComparison.OrdinalIgnoreCase) >= 0) {{
                    found = ch;
                    return false;
                }}
                return true;
            }}, IntPtr.Zero);
            return found == IntPtr.Zero;
        }}, IntPtr.Zero);
        return found;
    }}
}}
"@
$hwnd = [WinLV]::FindLiveViewer([uint32]{target_pid})
if ($hwnd -eq [IntPtr]::Zero) {{ exit 2 }}
$rect = New-Object WinLV+RECT
[WinLV]::GetClientRect($hwnd, [ref]$rect) | Out-Null
$pt = New-Object WinLV+POINT
$pt.X = 0; $pt.Y = 0
[WinLV]::ClientToScreen($hwnd, [ref]$pt) | Out-Null
$w = $rect.Right - $rect.Left
$h = $rect.Bottom - $rect.Top
if ($w -lt 80 -or $h -lt 80) {{ exit 3 }}
$bmp = New-Object System.Drawing.Bitmap($w, $h)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($pt.X, $pt.Y, 0, 0, (New-Object System.Drawing.Size($w, $h)))
$g.Dispose()

# Sample center 60% of Live Viewer to detect unstarted [READY] blank grey/black canvas
$samples = New-Object System.Collections.Generic.List[double]
$x0 = [int]($w * 0.2); $x1 = [int]($w * 0.8)
$y0 = [int]($h * 0.25); $y1 = [int]($h * 0.85)
$stepX = [Math]::Max(1, [int](($x1 - $x0) / 10))
$stepY = [Math]::Max(1, [int](($y1 - $y0) / 10))
for ($sx = $x0; $sx -lt $x1; $sx += $stepX) {{
    for ($sy = $y0; $sy -lt $y1; $sy += $stepY) {{
        $px = $bmp.GetPixel($sx, $sy)
        $lum = 0.299 * $px.R + 0.587 * $px.G + 0.114 * $px.B
        $samples.Add($lum)
    }}
}}
$mean = 0.0
foreach ($v in $samples) {{ $mean += $v }}
if ($samples.Count -gt 0) {{ $mean /= $samples.Count }}
$var = 0.0
foreach ($v in $samples) {{ $d = $v - $mean; $var += $d * $d }}
if ($samples.Count -gt 0) {{ $var /= $samples.Count }}
$isBlank = if ($var -lt 4.0) {{ 1 }} else {{ 0 }}

$maxW = {int(max_width)}
if ($w -gt $maxW) {{
    $nh = [int][Math]::Round($h * ($maxW / [double]$w))
    $resized = New-Object System.Drawing.Bitmap($maxW, $nh)
    $rg = [System.Drawing.Graphics]::FromImage($resized)
    $rg.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $rg.DrawImage($bmp, 0, 0, $maxW, $nh)
    $rg.Dispose()
    $bmp.Dispose()
    $bmp = $resized
    $w = $maxW; $h = $nh
}}
$bmp.Save('{escaped_out}', [System.Drawing.Imaging.ImageFormat]::Jpeg)
$bmp.Dispose()
Write-Output "$w,$h,$isBlank"
exit 0
"""
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            startupinfo=startupinfo,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            timeout=8.0,
        )
    except Exception as exc:
        return {"ok": False, "error": f"抓取 Octane Live Viewer 异常: {exc}"}

    if proc.returncode == 0 and os.path.isfile(out_path):
        w, h, is_blank = int(max_width), int(max_width * 9 // 16), False
        try:
            parts = proc.stdout.strip().splitlines()[-1].split(",")
            w, h = int(parts[0]), int(parts[1])
            if len(parts) >= 3:
                is_blank = (parts[2].strip() == "1")
        except Exception:
            pass
        with open(out_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        return {
            "ok": True,
            "windowFound": True,
            "isBlank": is_blank,
            "mode": "octane_live",
            "source": "octane_live_viewer",
            "width": w,
            "height": h,
            "imagePath": out_path,
            "previewFile": fname,
            "_image": {"base64": b64, "mimeType": "image/jpeg"},
        }
    return {
        "ok": False,
        "windowFound": False,
        "isBlank": True,
        "error": "未找到当前 Cinema 4D 进程的独立 Octane Live Viewer 窗口（请确认 Live Viewer 已打开且未最小化/未完全被遮挡）。",
    }


def _start_octane_live_viewer_main(open_window=True):
    """Run on C4D's main thread to open Octane Live Viewer and start live rendering."""
    if open_window:
        try:
            c4d.CallCommand(ID_OCTANE_LIVE_VIEWER_WIN)
        except Exception:
            pass
    try:
        c4d.CallCommand(ID_OCTANE_START_RENDER)
    except Exception:
        pass
    try:
        c4d.EventAdd()
    except Exception:
        pass
    return True


def _render_preview_async_aware(args):
    """Non-blocking wrapper for render_preview so Octane Live Viewer can open/start and render
    while Cinema 4D's main thread stays completely responsive."""
    mode = str(args.get("mode") or "auto").lower().strip()
    max_width = max(256, min(int(args.get("max_width", 1024) or 1024), 2048))
    auto_start = bool(args.get("auto_start", True))
    force_start = bool(args.get("force_start", False))
    wait_sec = max(0.5, min(float(args.get("wait_sec", 3.5) or 3.5), 15.0))
    frame = args.get("frame")

    def _prep_doc():
        doc = c4d.documents.GetActiveDocument()
        if doc is None:
            return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}
        fps = int(doc.GetFps() or 30)
        if frame is not None:
            doc.SetTime(c4d.BaseTime(int(frame), fps))
            doc.ExecutePasses(None, True, True, True, c4d.BUILDFLAGS_NONE)
            c4d.EventAdd()
        return {
            "ok": True,
            "renderer": _get_renderer_name(doc),
            "frame": int(doc.GetTime().GetFrame(fps)),
        }

    meta = _run_in_main_thread(_prep_doc)
    if not meta.get("ok"):
        return meta

    renderer = meta["renderer"]
    cur_frame = meta["frame"]

    if mode == "octane_live" or (mode == "auto" and renderer == "Octane"):
        lv_res = _capture_octane_live_viewer(max_width=max_width)
        need_start = force_start or (auto_start and (not lv_res.get("windowFound") or lv_res.get("isBlank")))
        auto_started = False

        if need_start:
            _run_in_main_thread(_start_octane_live_viewer_main, open_window=not lv_res.get("windowFound"))
            auto_started = True
            # Sleep on background thread (NEVER blocking C4D's main thread!) so Octane renders samples
            if not _is_main_thread():
                time.sleep(wait_sec)
            lv_res = _capture_octane_live_viewer(max_width=max_width)
            # If still blank right after cold-starting Octane GPU kernel, give it one extra short breath
            if lv_res.get("windowFound") and lv_res.get("isBlank") and not _is_main_thread():
                time.sleep(2.0)
                lv_res = _capture_octane_live_viewer(max_width=max_width)

        if lv_res.get("ok") and not lv_res.get("isBlank"):
            lv_res["frame"] = cur_frame
            lv_res["autoStarted"] = auto_started
            return lv_res

        # If window found & rendered or user explicitly wants octane_live even if dark scene
        if lv_res.get("ok") and auto_started:
            lv_res["frame"] = cur_frame
            lv_res["autoStarted"] = True
            lv_res["note"] = "已自动启动 Octane Live Viewer 并抓取当前画面。"
            return lv_res

        fallback_args = dict(args)
        fallback_args["mode"] = "viewport"
        fallback_args["_lv_note"] = (lv_res.get("error") or "Octane Live Viewer 未返回有效画面。") + " 已自动回退到视口预览。"
        return _run_in_main_thread(_tool_render_preview, fallback_args)

    next_args = dict(args)
    if mode == "auto":
        next_args["mode"] = "viewport"
    return _run_in_main_thread(_tool_render_preview, next_args)


def _tool_render_preview(args):
    doc = c4d.documents.GetActiveDocument()
    if doc is None:
        return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}

    mode = str(args.get("mode") or "viewport").lower().strip()
    max_width = max(256, min(int(args.get("max_width", 1024) or 1024), 2048))
    frame = args.get("frame")
    lv_fallback_note = str(args.get("_lv_note") or "")

    fps = int(doc.GetFps() or 30)
    prev_time = doc.GetTime()
    if frame is not None:
        doc.SetTime(c4d.BaseTime(int(frame), fps))
        doc.ExecutePasses(None, True, True, True, c4d.BUILDFLAGS_NONE)

    try:
        rd = doc.GetActiveRenderData()
        rd_data = rd.GetDataInstance().GetClone() if rd else c4d.BaseContainer()

        orig_w = max(1, int(rd_data[c4d.RDATA_XRES] or 1280))
        orig_h = max(1, int(rd_data[c4d.RDATA_YRES] or 720))
        scale = min(1.0, float(max_width) / float(orig_w))
        out_w = max(256, int(round(orig_w * scale)))
        out_h = max(144, int(round(orig_h * scale)))

        rd_data[c4d.RDATA_XRES] = out_w
        rd_data[c4d.RDATA_YRES] = out_h
        rd_data[c4d.RDATA_SAVEIMAGE] = False
        rd_data[c4d.RDATA_MULTIPASS_SAVEIMAGE] = False

        if mode == "viewport":
            # 300001061 = RDATA_RENDERENGINE_PREVIEWHARDWARE (Viewport Renderer)
            rd_data[c4d.RDATA_RENDERENGINE] = getattr(c4d, "RDATA_RENDERENGINE_PREVIEWHARDWARE", 300001061)

        bmp = c4d.bitmaps.BaseBitmap()
        bmp.Init(out_w, out_h, depth=24)

        flags = c4d.RENDERFLAGS_EXTERNAL | c4d.RENDERFLAGS_NODOCUMENTCLONE
        res_code = c4d.documents.RenderDocument(doc, rd_data, bmp, flags)
        if res_code != c4d.RENDERRESULT_OK and mode == "viewport":
            # Fallback to Standard engine if Hardware OpenGL preview is unavailable
            rd_data[c4d.RDATA_RENDERENGINE] = getattr(c4d, "RDATA_RENDERENGINE_STANDARD", 0)
            res_code = c4d.documents.RenderDocument(doc, rd_data, bmp, flags)

        if res_code != c4d.RENDERRESULT_OK:
            return {"ok": False, "error": f"Cinema 4D 渲染预览失败 (错误码 {res_code})。"}

        os.makedirs(PREVIEW_DIR, exist_ok=True)
        fname = f"preview_{int(time.time() * 1000)}.jpg"
        out_path = os.path.join(PREVIEW_DIR, fname)

        save_res = bmp.Save(out_path, c4d.FILTER_JPG, c4d.BaseContainer(), c4d.SAVEBIT_NONE)
        if save_res != c4d.IMAGERESULT_OK or not os.path.isfile(out_path):
            return {"ok": False, "error": f"保存预览图失败 (错误码 {save_res})。"}

        with open(out_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")

        out_payload = {
            "ok": True,
            "mode": mode,
            "width": out_w,
            "height": out_h,
            "frame": int(doc.GetTime().GetFrame(fps)),
            "imagePath": out_path,
            "previewFile": fname,
            "_image": {"base64": b64, "mimeType": "image/jpeg"},
        }
        if lv_fallback_note:
            out_payload["note"] = lv_fallback_note
        return out_payload
    finally:
        if frame is not None:
            doc.SetTime(prev_time)
            c4d.EventAdd()


# ---------------------------------------------------------------------------
# Tool 10: list_plugins
# ---------------------------------------------------------------------------
def _tool_list_plugins(args):
    query = str(args.get("query") or "").strip().lower()
    limit = max(1, min(int(args.get("limit", 80) or 80), 300))
    terms = [t.strip() for t in query.split("|") if t.strip()] if query else []

    plugins_out = []
    try:
        plist = c4d.plugins.FilterPluginList(c4d.PLUGINTYPE_ANY, True) or []
        for p in plist:
            pname = str(p.GetName() or "").strip()
            pid = p.GetID()
            if not pname:
                continue
            if terms and not any(t in pname.lower() for t in terms):
                continue
            plugins_out.append({"name": pname, "id": pid})
            if len(plugins_out) >= limit:
                break
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "count": len(plugins_out), "plugins": plugins_out}


# ---------------------------------------------------------------------------
# Tool 11: gsg_library (Greyscalegorilla Plus PBR Materials, HDRIs & Gobos)
# ---------------------------------------------------------------------------
_PBR_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".exr", ".hdr", ".bmp")


def _find_gsg_root(custom_root=""):
    if custom_root and os.path.isdir(custom_root):
        return custom_root
    home = os.path.expanduser("~")
    candidates = [
        r"D:\Greyscalegorilla",
        r"C:\Greyscalegorilla",
        r"E:\Greyscalegorilla",
        r"F:\Greyscalegorilla",
        os.path.join(home, "Documents", "Greyscalegorilla"),
        os.path.join(home, "Greyscalegorilla"),
        os.path.join(os.environ.get("PROGRAMDATA", r"C:\ProgramData"), "Greyscalegorilla"),
    ]
    for p in candidates:
        if p and os.path.isdir(p):
            return p
    return ""


def _scan_pbr_folder(folder_path):
    """Classify PBR texture maps inside a GSG material folder into standard channels."""
    channels = {}
    if not folder_path or not os.path.isdir(folder_path):
        return channels
    files = sorted(os.listdir(folder_path))
    for fname in files:
        low = fname.lower()
        if not low.endswith(_PBR_IMAGE_EXTS):
            continue
        if "mask" in low or "edgetint" in low:
            continue
        full = os.path.join(folder_path, fname)
        if not os.path.isfile(full):
            continue
        if any(k in low for k in ("_basecolor", "_albedo", "_diff", "_color", "_col.")):
            channels.setdefault("basecolor", full)
        elif any(k in low for k in ("_metallic", "_metal")):
            channels.setdefault("metallic", full)
        elif any(k in low for k in ("_roughness", "_rough")):
            channels.setdefault("roughness", full)
        elif any(k in low for k in ("_norm", "_normal")) and "coat" not in low:
            channels.setdefault("normal", full)
        elif any(k in low for k in ("_bump", "_height", "_disp")):
            channels.setdefault("bump", full)
    return channels


def _tool_gsg_library(args):
    action = str(args.get("action") or "info").lower().strip()
    root = _find_gsg_root(str(args.get("custom_root") or "").strip())
    if not root:
        return {
            "ok": False,
            "error": "未在本机检测到 Greyscalegorilla 资产目录（可通过 custom_root 指定路径）。",
        }

    query = str(args.get("query") or "").strip().lower()
    terms = [t.strip() for t in query.split("|") if t.strip()] if query else []
    limit = max(1, min(int(args.get("limit", 40) or 40), 150))

    mat_root = os.path.join(root, "materials")
    hdri_root = os.path.join(root, "hdris")
    gobo_root = os.path.join(root, "gobos")

    if action == "info":
        packs = []
        if os.path.isdir(mat_root):
            packs = sorted(d for d in os.listdir(mat_root) if os.path.isdir(os.path.join(mat_root, d)))
        hdri_packs = []
        if os.path.isdir(hdri_root):
            hdri_packs = sorted(d for d in os.listdir(hdri_root) if os.path.isdir(os.path.join(hdri_root, d)))
        gobo_packs = []
        if os.path.isdir(gobo_root):
            gobo_packs = sorted(d for d in os.listdir(gobo_root) if os.path.isdir(os.path.join(gobo_root, d)))
        return {
            "ok": True,
            "root": root,
            "materialPacks": packs,
            "hdriPacks": hdri_packs,
            "goboPacks": gobo_packs,
        }

    if action == "search_materials":
        if not os.path.isdir(mat_root):
            return {"ok": False, "error": f"未找到材质目录: {mat_root}"}
        matches = []
        for pack in sorted(os.listdir(mat_root)):
            pack_dir = os.path.join(mat_root, pack)
            if not os.path.isdir(pack_dir):
                continue
            for item in sorted(os.listdir(pack_dir)):
                item_dir = os.path.join(pack_dir, item)
                if not os.path.isdir(item_dir) or "additional_maps" in item.lower():
                    continue
                hay = f"{pack} {item}".lower()
                if terms and not any(t in hay for t in terms):
                    continue
                maps = _scan_pbr_folder(item_dir)
                if not maps:
                    continue
                matches.append({
                    "name": item,
                    "pack": pack,
                    "material_dir": item_dir,
                    "channels": sorted(maps.keys()),
                })
                if len(matches) >= limit:
                    break
            if len(matches) >= limit:
                break
        return {"ok": True, "root": root, "count": len(matches), "materials": matches}

    if action == "apply_material":
        mat_dir = str(args.get("material_dir") or "").strip()
        if not mat_dir or not os.path.isdir(mat_dir):
            return {"ok": False, "error": f"无效的 GSG 材质目录: {mat_dir}"}
        maps = _scan_pbr_folder(mat_dir)
        if not maps:
            return {"ok": False, "error": f"在目录中未找到可用的 PBR 贴图: {mat_dir}"}
        mat_name = str(args.get("name") or os.path.basename(mat_dir)).strip()
        mat_args = {
            "name": mat_name,
            "type": args.get("type") or "auto",
            "assign_to": args.get("assign_to") or [],
            "image_path": maps.get("basecolor", ""),
            "metallic_map": maps.get("metallic", ""),
            "roughness_map": maps.get("roughness", ""),
            "normal_map": maps.get("normal", ""),
            "bump_map": maps.get("bump", ""),
        }
        res = _tool_manage_materials(mat_args)
        if isinstance(res, dict):
            res["gsgMaterialDir"] = mat_dir
            res["wiredChannels"] = sorted(maps.keys())
        return res

    if action in ("search_hdris", "search_gobos"):
        base_dir = hdri_root if action == "search_hdris" else gobo_root
        if not os.path.isdir(base_dir):
            return {"ok": False, "error": f"未找到目录: {base_dir}"}
        exts = (".hdr", ".exr", ".jpg", ".png") if action == "search_hdris" else _PBR_IMAGE_EXTS
        results = []
        for dirpath, _dnames, fnames in os.walk(base_dir):
            if "thumbnail" in dirpath.lower():
                continue
            for fn in sorted(fnames):
                if not fn.lower().endswith(exts):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, base_dir)
                if terms and not any(t in rel.lower() for t in terms):
                    continue
                results.append({"name": os.path.splitext(fn)[0], "path": full, "relPath": rel})
                if len(results) >= limit:
                    break
            if len(results) >= limit:
                break
        return {"ok": True, "root": base_dir, "count": len(results), "items": results}

    if action == "apply_hdri":
        hdri_path = str(args.get("hdri_path") or "").strip()
        if not hdri_path or not os.path.isfile(hdri_path):
            return {"ok": False, "error": f"无效的 HDRI 文件路径: {hdri_path}"}
        doc = c4d.documents.GetActiveDocument()
        if doc is None:
            return {"ok": False, "error": "当前没有打开的 Cinema 4D 场景文档。"}
        renderer = _get_renderer_name(doc)
        doc.StartUndo()
        try:
            sky = _find_object(doc, "GSG_HDRI_Sky")
            if sky is None:
                sky = c4d.BaseObject(5105)  # Osky
                sky.SetName("GSG_HDRI_Sky")
                doc.InsertObject(sky)
                doc.AddUndo(c4d.UNDOTYPE_NEWOBJ, sky)
            else:
                doc.AddUndo(c4d.UNDOTYPE_CHANGE, sky)

            if renderer == "Octane":
                env_tag = sky.GetTag(ID_OCTANE_ENV_TAG)
                if env_tag is None:
                    env_tag = c4d.BaseTag(ID_OCTANE_ENV_TAG)
                    if env_tag:
                        sky.InsertTag(env_tag)
                if env_tag is not None:
                    sh = c4d.BaseShader(ID_OCTANE_IMAGE_TEXTURE)
                    if sh is not None:
                        file_param = getattr(c4d, "IMAGETEXTURE_FILE", None)
                        if file_param is not None:
                            try:
                                sh[file_param] = hdri_path
                            except Exception:
                                pass
                        env_tag.InsertShader(sh)
                        tex_param = getattr(c4d, "ENVIRONMENTTAG_TEXTURE", None)
                        if tex_param is not None:
                            try:
                                env_tag[tex_param] = sh
                            except Exception:
                                pass
            else:
                mat_res = _tool_manage_materials({
                    "name": f"GSG_HDRI_{os.path.splitext(os.path.basename(hdri_path))[0]}",
                    "type": "standard",
                    "image_path": hdri_path,
                    "assign_to": ["GSG_HDRI_Sky"],
                })
        finally:
            doc.EndUndo()
            c4d.EventAdd()
        return {"ok": True, "skyObject": sky.GetName(), "renderer": renderer, "hdriPath": hdri_path}

    return {"ok": False, "error": f"未知 gsg_library action: {action}"}


# ---------------------------------------------------------------------------
# Tool Registry & Dispatcher
# ---------------------------------------------------------------------------
TOOL_DEFINITIONS = [
    {
        "name": "scene_overview",
        "description": "Inspect the active Cinema 4D document: .c4d path, version, active renderer, resolution, fps, frame range, active camera, selected objects, object hierarchy, materials, and takes.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_all_objects": {"type": "boolean", "default": True},
                "limit": {"type": "integer", "default": 150},
            },
        },
    },
    {
        "name": "get_object_info",
        "description": "Get detailed info on specific Cinema 4D objects (or currently selected objects): transforms (position, HPB rotation_deg, scale), bounding box, polygon/point count, tags, materials, children, and animation tracks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "names": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "create_objects",
        "description": "Create one or more Cinema 4D primitives, lights, cameras, splines, generators, MoGraph, Redshift, or Octane objects (cube, sphere, cylinder, cone, plane, torus, capsule, null, camera, light, rs_light, rs_camera, oct_light, oct_camera, oct_sky, oct_daylight, floor, sky, text, motext, subdivision, extrude, cloner, matrix, effector_plain, effector_random, effector_step, etc.).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "objects": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "name": {"type": "string"},
                            "position": {"type": "array", "items": {"type": "number"}},
                            "rotation_deg": {"type": "array", "items": {"type": "number"}},
                            "scale": {"type": "array", "items": {"type": "number"}},
                            "parent": {"type": "string"},
                            "size": {},
                            "radius": {"type": "number"},
                            "height": {"type": "number"},
                            "segments": {"type": "integer"},
                            "light_type": {"type": "string"},
                            "color": {"type": "array", "items": {"type": "number"}},
                            "intensity": {"type": "number"},
                            "focal_length": {"type": "number"},
                            "text": {"type": "string"},
                        },
                        "required": ["type"],
                    },
                },
                "undo_name": {"type": "string"},
            },
            "required": ["objects"],
        },
    },
    {
        "name": "modify_objects",
        "description": "Modify existing Cinema 4D objects: rename, set position/rotation_deg/scale, toggle editor/render visibility, reparent, add tags (phong, target, compositing, display, protection, align_to_spline, redshift_object, octane_object, octane_camera, octane_light, octane_env), or set c4d parameter IDs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "updates": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            "new_name": {"type": "string"},
                            "position": {"type": "array", "items": {"type": "number"}},
                            "rotation_deg": {"type": "array", "items": {"type": "number"}},
                            "scale": {"type": "array", "items": {"type": "number"}},
                            "editor_visible": {"type": "boolean"},
                            "render_visible": {"type": "boolean"},
                            "parent": {"type": "string"},
                            "add_tag": {"type": "string"},
                            "params": {"type": "object"},
                        },
                        "required": ["name"],
                    },
                },
                "undo_name": {"type": "string"},
            },
            "required": ["updates"],
        },
    },
    {
        "name": "delete_objects",
        "description": "Delete one or more Cinema 4D objects by name (with Undo support).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "names": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["names"],
        },
    },
    {
        "name": "manage_materials",
        "description": "Create or update a Standard, Octane Universal, or Redshift Node Material (auto-matches active renderer when type='auto') with base_color RGB 0-1, metallic, roughness, ior, transparency, emission_color, emission_strength, image_path, and assign it to target objects.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "type": {"type": "string", "enum": ["auto", "standard", "octane", "redshift"], "default": "auto"},
                "assign_to": {"type": "array", "items": {"type": "string"}},
                "base_color": {"type": "array", "items": {"type": "number"}},
                "metallic": {"type": "number"},
                "roughness": {"type": "number"},
                "ior": {"type": "number"},
                "transparency": {"type": "number"},
                "emission_color": {"type": "array", "items": {"type": "number"}},
                "emission_strength": {"type": "number"},
                "image_path": {"type": "string"},
                "metallic_map": {"type": "string"},
                "roughness_map": {"type": "string"},
                "normal_map": {"type": "string"},
                "bump_map": {"type": "string"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "manage_mograph",
        "description": "Create or configure a Cinema 4D MoGraph Cloner (mode: grid/linear/radial/object/honeycomb, count, size, radius) and attach/configure Effectors (plain, random, step, shader, delay, formula, pushapart).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "cloner_name": {"type": "string"},
                "mode": {"type": "string", "enum": ["grid", "linear", "radial", "object", "honeycomb"]},
                "count": {},
                "size": {"type": "array", "items": {"type": "number"}},
                "radius": {"type": "number"},
                "effectors": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "type": {"type": "string"},
                            "name": {"type": "string"},
                            "strength": {"type": "number"},
                            "position": {"type": "array", "items": {"type": "number"}},
                            "rotation_deg": {"type": "array", "items": {"type": "number"}},
                            "scale": {"type": "array", "items": {"type": "number"}},
                        },
                    },
                },
            },
            "required": ["cloner_name"],
        },
    },
    {
        "name": "run_python",
        "description": "Execute arbitrary Cinema 4D Python (`c4d`, `doc`, `op`, `maxon`) safely on the main thread inside a single Undo step with optional auto-rollback on error. Set `result = ...` to return structured data.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "undo_name": {"type": "string"},
                "rollback_on_error": {"type": "boolean", "default": True},
            },
            "required": ["code"],
        },
    },
    {
        "name": "render_preview",
        "description": "Capture a JPEG preview of the Cinema 4D scene for visual self-inspection: `mode='octane_live'` grabs the Octane Live Viewer window directly (and if closed or in [READY] unstarted state, automatically opens Live Viewer & triggers Start OctaneRender when `auto_start=True`!), `mode='viewport'` uses fast Viewport Renderer, `mode='render'` renders with the active engine, and `mode='auto'` prefers Octane Live Viewer when Octane is active else Viewport.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["auto", "octane_live", "viewport", "render"], "default": "auto"},
                "max_width": {"type": "integer", "default": 1024},
                "frame": {"type": "integer"},
                "auto_start": {"type": "boolean", "default": True},
                "wait_sec": {"type": "number", "default": 3.5},
            },
        },
    },
    {
        "name": "list_plugins",
        "description": "List installed Cinema 4D plugins and render engines (supports '|' OR query filter, e.g. 'redshift|octane|arnold').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 80},
            },
        },
    },
    {
        "name": "gsg_library",
        "description": "Browse and apply local Greyscalegorilla Plus assets (PBR materials, HDRIs, Gobos). Actions: 'info' (list installed GSG packs), 'search_materials' (search PBR materials by '|' OR query), 'apply_material' (auto-wire BaseColor/Metallic/Roughness/Normal/Bump into Octane Universal / Redshift / Standard and assign to objects), 'search_hdris', 'apply_hdri', 'search_gobos'.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["info", "search_materials", "apply_material", "search_hdris", "apply_hdri", "search_gobos"],
                    "default": "info",
                },
                "query": {"type": "string"},
                "material_dir": {"type": "string"},
                "hdri_path": {"type": "string"},
                "name": {"type": "string"},
                "type": {"type": "string", "enum": ["auto", "standard", "octane", "redshift"], "default": "auto"},
                "assign_to": {"type": "array", "items": {"type": "string"}},
                "custom_root": {"type": "string"},
                "limit": {"type": "integer", "default": 40},
            },
            "required": ["action"],
        },
    },
]

_TOOL_HANDLERS = {
    "scene_overview": _tool_scene_overview,
    "get_object_info": _tool_get_object_info,
    "create_objects": _tool_create_objects,
    "modify_objects": _tool_modify_objects,
    "delete_objects": _tool_delete_objects,
    "manage_materials": _tool_manage_materials,
    "manage_mograph": _tool_manage_mograph,
    "run_python": _tool_run_python,
    "render_preview": _tool_render_preview,
    "list_plugins": _tool_list_plugins,
    "gsg_library": _tool_gsg_library,
}


def execute_tool(name, arguments=None):
    """Execute a C4D tool on Cinema 4D's main thread and return a JSON-serializable dict."""
    handler = _TOOL_HANDLERS.get(name)
    if handler is None:
        return {"ok": False, "error": f"未知工具: {name}"}
    if c4d is None:
        return {"ok": False, "error": "当前未运行在 Cinema 4D 环境中。"}
    try:
        if name == "render_preview":
            return _render_preview_async_aware(arguments or {})
        return _run_in_main_thread(handler, arguments or {})
    except Exception as exc:
        return {"ok": False, "error": str(exc), "traceback": traceback.format_exc()[-1500:]}
