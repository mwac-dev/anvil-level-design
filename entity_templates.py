"""
Entity Templates - Prefab/Entity Template Data Model & JSON Persistence

Defines the data model for prefab templates (AnvilPrefabTemplate) and
per-object instance metadata (AnvilPrefabFieldValue). Handles serialization
to/from prefab_templates.json next to the .blend file.
"""

import json
import os

import bpy
from bpy.app.handlers import persistent
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)
from bpy.types import PropertyGroup

from .utils import debug_log

PREFAB_TEMPLATES_VERSION = "1.0"


# ---------------------------------------------------------------------------
# PropertyGroups
# ---------------------------------------------------------------------------


class AnvilPrefabFieldDef(PropertyGroup):
    """A single metadata field definition within a prefab template."""

    field_name: StringProperty(name="Name", default="")

    field_type: EnumProperty(
        name="Type",
        items=[
            ("STRING", "String", "Text value"),
            ("FLOAT", "Float", "Floating-point number"),
            ("INT", "Int", "Integer number"),
            ("BOOL", "Bool", "True/False value"),
            (
                "PREFAB_REF",
                "Prefab Ref",
                "Reference to another prefab instance (eyedropper picker)",
            ),
            (
                'PREFAB_REFS_ARRAY',
                'Prefab Refs Array',
                'Array of references to other prefab instances',
            ),
        ],
        default="STRING",
    )

    default_string: StringProperty(name="Default", default="")
    default_float: FloatProperty(name="Default", default=0.0)
    default_int: IntProperty(name="Default", default=0)
    default_bool: BoolProperty(name="Default", default=False)
    description: StringProperty(name="Description", default="")


class AnvilPrefabTemplate(PropertyGroup):
    """A full prefab template definition."""

    template_name: StringProperty(name="Name", default="New Prefab")

    category: StringProperty(
        name="Category",
        default="General",
        description="Category grouping, e.g. Triggers, Doors, Pickups",
    )

    fields: CollectionProperty(type=AnvilPrefabFieldDef)
    active_field_index: IntProperty(name="Active Field", default=0)

    proxy_mesh: PointerProperty(
        type=bpy.types.Object,
        name="Proxy Object",
        description="Object (with optional children) to use as visual proxy. "
        "The entire hierarchy is instanced as non-selectable children of the prefab empty",
    )

    is_trigger: BoolProperty(
        name="Is Trigger",
        default=False,
        description="Mark this prefab type as a trigger volume",
    )

    color: FloatVectorProperty(
        name="Color",
        subtype="COLOR",
        default=(0.2, 0.6, 1.0),
        min=0.0,
        max=1.0,
        size=3,
        description="Display color for viewport visualization",
    )


class AnvilPrefabRefEntry(PropertyGroup):
    """A single entry in a PREFAB_REFS_ARRAY, holding one object reference."""

    ref_object: PointerProperty(
        type=bpy.types.Object,
        name='Reference',
        description='Referenced prefab object',
    )


class AnvilPrefabFieldValue(PropertyGroup):
    """A single metadata field instance value stored on a per-object basis."""

    field_name: StringProperty(name="Field Name", default="")

    field_type: StringProperty(
        name="Field Type",
        default="STRING",
        description="Mirrored from template for self-contained export",
    )

    value_string: StringProperty(name="Value", default="")
    value_float: FloatProperty(name="Value", default=0.0)
    value_int: IntProperty(name="Value", default=0)
    value_bool: BoolProperty(name="Value", default=False)

    ref_object: PointerProperty(
        type=bpy.types.Object,
        name="Reference",
        description="Referenced prefab object (for PREFAB_REF fields)",
    )

    ref_objects: CollectionProperty(
        type=AnvilPrefabRefEntry,
    )


# ---------------------------------------------------------------------------
# JSON Persistence
# ---------------------------------------------------------------------------


def get_templates_filepath():
    """Get path to prefab_templates.json next to the .blend file.

    Returns:
        Path string, or None if blend file is not saved.
    """
    blend_filepath = bpy.data.filepath
    if not blend_filepath:
        return None
    blend_dir = os.path.dirname(blend_filepath)
    return os.path.join(blend_dir, "prefab_templates.json")


def templates_to_json(scene):
    """Serialize all AnvilPrefabTemplate entries from the scene into a
    JSON-compatible dict.

    Args:
        scene: The Blender scene whose templates to serialize.

    Returns:
        Dict suitable for ``json.dump``.
    """
    templates_list = []

    for tmpl in scene.anvil_prefab_templates:
        fields_list = []
        for field in tmpl.fields:
            fields_list.append(
                {
                    "name": field.field_name,
                    "type": field.field_type,
                    "default_string": field.default_string,
                    "default_float": field.default_float,
                    "default_int": field.default_int,
                    "default_bool": field.default_bool,
                    "description": field.description,
                }
            )

        proxy_name = tmpl.proxy_mesh.name if tmpl.proxy_mesh else None

        templates_list.append(
            {
                "name": tmpl.template_name,
                "category": tmpl.category,
                "is_trigger": tmpl.is_trigger,
                "color": [tmpl.color[0], tmpl.color[1], tmpl.color[2]],
                "proxy_mesh": proxy_name,
                "fields": fields_list,
            }
        )

    return {
        "version": PREFAB_TEMPLATES_VERSION,
        "templates": templates_list,
    }


def templates_from_json(scene, data):
    """Deserialize JSON data into the scene's prefab_templates collection.

    Clears existing templates first.

    Args:
        scene: The Blender scene to populate.
        data: Dict previously produced by ``templates_to_json`` (or loaded
              from *prefab_templates.json*).
    """
    scene.anvil_prefab_templates.clear()

    version = data.get("version", "1.0")
    debug_log(f"[PrefabTemplates] Loading templates (version {version})")

    for tmpl_data in data.get("templates", []):
        tmpl = scene.anvil_prefab_templates.add()
        tmpl.template_name = tmpl_data.get("name", "Unnamed")
        tmpl.category = tmpl_data.get("category", "General")
        tmpl.is_trigger = tmpl_data.get("is_trigger", False)

        color = tmpl_data.get("color", [0.2, 0.6, 1.0])
        if isinstance(color, list) and len(color) >= 3:
            tmpl.color = (color[0], color[1], color[2])

        proxy_name = tmpl_data.get("proxy_mesh")
        if proxy_name and proxy_name in bpy.data.objects:
            tmpl.proxy_mesh = bpy.data.objects[proxy_name]
        else:
            tmpl.proxy_mesh = None

        for field_data in tmpl_data.get("fields", []):
            field = tmpl.fields.add()
            field.field_name = field_data.get("name", "")
            field.field_type = field_data.get("type", "STRING")
            field.default_string = field_data.get("default_string", "")
            field.default_float = field_data.get("default_float", 0.0)
            field.default_int = field_data.get("default_int", 0)
            field.default_bool = field_data.get("default_bool", False)
            field.description = field_data.get("description", "")

    debug_log(
        f"[PrefabTemplates] Loaded {len(scene.anvil_prefab_templates)} template(s)"
    )


def sync_templates_to_file(dummy=None):
    """Write templates to prefab_templates.json.  Called on blend save."""
    scene = bpy.context.scene
    if scene is None:
        return

    filepath = get_templates_filepath()
    if filepath is None:
        debug_log("[PrefabTemplates] Cannot save to file: blend file not saved")
        return

    data = templates_to_json(scene)

    try:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        debug_log(f"[PrefabTemplates] Saved to: {filepath}")
    except IOError as e:
        print(
            f"Anvil PrefabTemplates: Error writing prefab_templates.json: {e}",
            flush=True,
        )


def sync_templates_from_file(dummy=None):
    """Read templates from prefab_templates.json into scene.  Called on blend load."""
    scene = bpy.context.scene
    if scene is None:
        return

    filepath = get_templates_filepath()
    if filepath is None:
        debug_log("[PrefabTemplates] Cannot load: blend file not saved")
        return

    if not os.path.exists(filepath):
        debug_log(f"[PrefabTemplates] File not found: {filepath}")
        return

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        debug_log(f"[PrefabTemplates] Read from: {filepath}")
        templates_from_json(scene, data)
    except (json.JSONDecodeError, IOError) as e:
        print(
            f"Anvil PrefabTemplates: Error reading prefab_templates.json: {e}",
            flush=True,
        )


# ---------------------------------------------------------------------------
# Persistent handlers (thin wrappers so @persistent is applied correctly)
# ---------------------------------------------------------------------------


@persistent
def _on_save_pre(dummy):
    """Sync prefab templates to JSON on blend save."""
    sync_templates_to_file()


@persistent
def _on_load_post(dummy):
    """Sync prefab templates from JSON on blend load."""
    sync_templates_from_file()


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------

_classes = (
    AnvilPrefabFieldDef,
    AnvilPrefabRefEntry,
    AnvilPrefabFieldValue,
    AnvilPrefabTemplate,
)


def register():
    for cls in _classes:
        bpy.utils.register_class(cls)

    bpy.types.Scene.anvil_prefab_templates = CollectionProperty(
        type=AnvilPrefabTemplate,
    )
    bpy.types.Scene.anvil_active_prefab_template_index = IntProperty(
        name="Active Prefab Template",
        default=0,
    )

    bpy.types.Object.anvil_prefab_type = StringProperty(
        name="Prefab Type",
        default="",
        description="Name of the prefab template this object is an instance of",
    )
    bpy.types.Object.anvil_prefab_metadata = CollectionProperty(
        type=AnvilPrefabFieldValue,
    )

    if _on_save_pre not in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.append(_on_save_pre)
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)


def unregister():
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    if _on_save_pre in bpy.app.handlers.save_pre:
        bpy.app.handlers.save_pre.remove(_on_save_pre)

    del bpy.types.Object.anvil_prefab_metadata
    del bpy.types.Object.anvil_prefab_type

    del bpy.types.Scene.anvil_active_prefab_template_index
    del bpy.types.Scene.anvil_prefab_templates

    for cls in reversed(_classes):
        bpy.utils.unregister_class(cls)
