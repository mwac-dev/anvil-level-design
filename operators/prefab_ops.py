"""
Prefab / Entity System Operators for the Anvil Level Design addon.

Provides operators for managing prefab templates, stamping instances via
a workspace tool (raycast onto surfaces), syncing fields, and
handling PREFAB_ID / PREFAB_REF metadata.
"""

import bpy
import gpu
from bpy.props import BoolProperty, EnumProperty, StringProperty
from bpy_extras.view3d_utils import (
    location_3d_to_region_2d,
    region_2d_to_origin_3d,
    region_2d_to_vector_3d,
)
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector
from mathutils.geometry import intersect_line_plane

from ..utils import debug_log

# ---------------------------------------------------------------------------
# Proxy child management
# ---------------------------------------------------------------------------

# Custom-property key stamped on every instanced proxy child.
_PROXY_TAG = "anvil_is_proxy_child"


def _clear_proxy_children(obj):
    """Remove all proxy child objects from *obj* (recursive)."""
    to_remove = []

    def _gather(parent):
        for child in list(parent.children):
            if child.get(_PROXY_TAG):
                _gather(child)
                to_remove.append(child)

    _gather(obj)
    for child in to_remove:
        bpy.data.objects.remove(child, do_unlink=True)


def _instance_proxy_hierarchy(collection, prefab_empty, proxy_source):
    """Duplicate *proxy_source* and its children as non-selectable proxy
    children of *prefab_empty*.

    Creates linked duplicates (shared mesh data) so edits to the source
    mesh are reflected on every instance.
    """
    source_to_copy: dict[bpy.types.Object, bpy.types.Object] = {}

    def _dup(source):
        new_obj = source.copy()
        # Share mesh/curve/etc. data (linked duplicate)
        new_obj.name = f".proxy.{source.name}"
        new_obj[_PROXY_TAG] = True
        new_obj.hide_select = True
        collection.objects.link(new_obj)
        source_to_copy[source] = new_obj

        if source is proxy_source:
            # Root proxy child sits at the prefab empty's origin; keep
            # the source's rotation and scale so FBX import corrections
            # (e.g. -90° X) are preserved.
            new_obj.parent = prefab_empty
            new_obj.matrix_parent_inverse = Matrix.Identity(4)
            new_obj.location = (0, 0, 0)
            # rotation_euler / rotation_quaternion and scale are already
            # copied from source via .copy()
        else:
            # Sub-children: parent to corresponding new copy and keep
            # the original local transform relationship.
            new_obj.parent = source_to_copy[source.parent]
            new_obj.matrix_parent_inverse = source.matrix_parent_inverse.copy()

        for child in source.children:
            _dup(child)

    _dup(proxy_source)

# ---------------------------------------------------------------------------
# Module-level cache for dynamic enum items (prevents GC issues in Blender)
# ---------------------------------------------------------------------------
_cached_template_items: list[tuple[str, str, str]] = []
_cached_sync_template_items: list[tuple[str, str, str]] = []


def _get_template_items(self, context):
    """Return a list of (identifier, name, description) tuples for every
    prefab template registered on the current scene.  The result is cached
    at module level so Blender's enum system doesn't garbage-collect it."""
    global _cached_template_items
    items: list[tuple[str, str, str]] = []
    if context and context.scene:
        for tmpl in context.scene.anvil_prefab_templates:
            items.append((tmpl.template_name, tmpl.template_name, ""))
    if not items:
        items = [("NONE", "(no templates)", "")]
    _cached_template_items = items
    return _cached_template_items


def _get_sync_template_items(self, context):
    """Return template items with an additional 'ALL' option at the front.
    Cached at module level to prevent Blender GC issues."""
    global _cached_sync_template_items
    items: list[tuple[str, str, str]] = [("ALL", "(All Templates)", "")]
    if context and context.scene:
        for tmpl in context.scene.anvil_prefab_templates:
            items.append((tmpl.template_name, tmpl.template_name, ""))
    _cached_sync_template_items = items
    return _cached_sync_template_items


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _unique_name(base: str, existing: set[str]) -> str:
    """Return *base* if it isn't in *existing*, otherwise append .001, .002 …"""
    if base not in existing:
        return base
    idx = 1
    while True:
        candidate = f"{base}.{idx:03d}"
        if candidate not in existing:
            return candidate
        idx += 1


def _copy_metadata(src_obj, dst_obj):
    """Copy all anvil_prefab_metadata entries from *src_obj* to *dst_obj*.

    Existing metadata on *dst_obj* is preserved; entries are appended.
    """
    for entry in src_obj.anvil_prefab_metadata:
        new_entry = dst_obj.anvil_prefab_metadata.add()
        new_entry.field_name = entry.field_name
        new_entry.field_type = entry.field_type
        new_entry.value_string = entry.value_string
        new_entry.value_float = entry.value_float
        new_entry.value_int = entry.value_int
        new_entry.value_bool = entry.value_bool
        new_entry.ref_object = entry.ref_object
        for ref_entry in entry.ref_objects:
            new_ref = new_entry.ref_objects.add()
            new_ref.ref_object = ref_entry.ref_object


def _replace_object(old_obj, new_obj):
    """Transfer prefab identity from *old_obj* to *new_obj*, link into the
    same collections, and remove *old_obj*.  Returns *new_obj*.
    """
    new_obj.matrix_world = old_obj.matrix_world.copy()
    new_obj.anvil_prefab_type = old_obj.anvil_prefab_type
    _copy_metadata(old_obj, new_obj)
    for coll in old_obj.users_collection:
        coll.objects.link(new_obj)
    bpy.data.objects.remove(old_obj, do_unlink=True)
    return new_obj


def _populate_metadata_from_template(obj, template):
    """Fill *obj.anvil_prefab_metadata* from *template.fields* using defaults."""
    obj.anvil_prefab_metadata.clear()
    for field_def in template.fields:
        entry = obj.anvil_prefab_metadata.add()
        entry.field_name = field_def.field_name
        entry.field_type = field_def.field_type

        if field_def.field_type == "STRING":
            entry.value_string = field_def.default_string
        elif field_def.field_type == "FLOAT":
            entry.value_float = field_def.default_float
        elif field_def.field_type == "INT":
            entry.value_int = field_def.default_int
        elif field_def.field_type == "BOOL":
            entry.value_bool = field_def.default_bool
        elif field_def.field_type == "PREFAB_REF":
            entry.value_string = field_def.default_string


def _create_prefab_object(context, template, location):
    """Create a prefab instance object at *location* and return it.

    Always creates an Empty.  If the template has a proxy object, the
    proxy hierarchy is instanced as non-selectable children of the empty.
    """
    scene = context.scene

    obj = bpy.data.objects.new(template.template_name, None)
    obj.empty_display_type = "CUBE"
    obj.empty_display_size = 0.5
    obj.location = location
    obj.color = (*template.color[:3], 1.0)

    obj.name = template.template_name
    obj.anvil_prefab_type = template.template_name

    collection = context.collection or scene.collection
    collection.objects.link(obj)

    if template.proxy_mesh:
        _instance_proxy_hierarchy(collection, obj, template.proxy_mesh)

    _populate_metadata_from_template(obj, template)

    return obj


def _find_3d_region_under_mouse(context, event):
    """Return the (region, rv3d) of the VIEW_3D area whose WINDOW region
    contains the absolute mouse position, or (None, None).

    Accounts for overlapping UI regions (sidebar, toolbar, etc.) that are
    drawn on top of the WINDOW region - if the mouse is over one of those,
    returns (None, None) so clicks go to the UI instead.
    """
    mx, my = event.mouse_x, event.mouse_y
    for area in context.screen.areas:
        if area.type != "VIEW_3D":
            continue
        for region in area.regions:
            if region.type != "WINDOW":
                continue
            if (
                region.x <= mx < region.x + region.width
                and region.y <= my < region.y + region.height
            ):
                # The WINDOW region extends under overlapping panels
                # (sidebar, toolbar, header, HUD).  Check whether the
                # mouse is actually over one of those instead.
                for other in area.regions:
                    if other.type == "WINDOW":
                        continue
                    if other.width == 0 or other.height == 0:
                        continue
                    if (
                        other.x <= mx < other.x + other.width
                        and other.y <= my < other.y + other.height
                    ):
                        return None, None
                # Find the rv3d for this area
                for space in area.spaces:
                    if space.type == "VIEW_3D":
                        return region, space.region_3d
    return None, None


def _snap_location(context, location):
    """Apply Blender's active snap settings to *location* and return it."""
    ts = context.scene.tool_settings
    if not ts.use_snap:
        return location

    snap_elements = ts.snap_elements
    if "INCREMENT" in snap_elements:
        for area in context.screen.areas:
            if area.type != "VIEW_3D":
                continue
            for space in area.spaces:
                if space.type == "VIEW_3D":
                    grid = space.overlay.grid_scale
                    subdivisions = space.overlay.grid_subdivisions
                    step = grid / subdivisions
                    location.x = round(location.x / step) * step
                    location.y = round(location.y / step) * step
                    location.z = round(location.z / step) * step
                    return location
    return location


def _collect_hierarchy(obj):
    """Return *obj* and all its descendants."""
    result = [obj]
    for child in obj.children:
        result.extend(_collect_hierarchy(child))
    return result


def _raycast_placement(context, event, exclude_obj=None):
    """Raycast from mouse into the scene for prefab placement.

    Args:
        exclude_obj: Optional object whose hierarchy will be hidden during
            the raycast so it cannot hit its own proxy children.

    Returns:
        tuple: (hit_location: Vector or None, hit_normal: Vector or None)

    Falls back to the ground plane (Z=0) when no geometry is hit.
    """
    region, rv3d = _find_3d_region_under_mouse(context, event)
    if region is None or rv3d is None:
        return (None, None)

    coord = (event.mouse_x - region.x, event.mouse_y - region.y)
    origin = region_2d_to_origin_3d(region, rv3d, coord)
    direction = region_2d_to_vector_3d(region, rv3d, coord)

    if origin is None or direction is None:
        return (None, None)

    hidden = []
    if exclude_obj is not None:
        for o in _collect_hierarchy(exclude_obj):
            if not o.hide_viewport:
                o.hide_viewport = True
                hidden.append(o)

    try:
        depsgraph = context.evaluated_depsgraph_get()
        hit, location, normal, _face_index, _obj, _matrix = context.scene.ray_cast(
            depsgraph, origin, direction
        )
    finally:
        for o in hidden:
            o.hide_viewport = False

    if hit:
        return (location.copy(), normal.copy())

    ground_point = Vector((0, 0, 0))
    ground_normal = Vector((0, 0, 1))
    pt = intersect_line_plane(
        origin, origin + direction * 10000, ground_point, ground_normal
    )
    if pt is not None:
        return (pt, ground_normal)

    return (None, None)


def _find_nearest_prefab(context, event, max_distance=None):
    """Find the prefab object nearest to the mouse cursor in screen space.

    Args:
        context: Blender context.
        event: Mouse event.
        max_distance: Optional max pixel distance from mouse to consider.

    Returns:
        The nearest prefab bpy.types.Object, or None.
    """
    region, rv3d = _find_3d_region_under_mouse(context, event)
    if region is None or rv3d is None:
        return None

    mouse = Vector((event.mouse_x - region.x, event.mouse_y - region.y))
    best_obj = None
    best_dist_sq = float("inf")

    for obj in context.scene.objects:
        if not getattr(obj, "anvil_prefab_type", ""):
            continue
        if obj.get(_PROXY_TAG):
            continue
        co_2d = location_3d_to_region_2d(region, rv3d, obj.matrix_world.translation)
        if co_2d is None:
            continue
        dist_sq = (co_2d - mouse).length_squared
        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_obj = obj

    if max_distance is not None and best_dist_sq > max_distance * max_distance:
        return None

    return best_obj


def _get_active_template(context):
    """Return the currently selected prefab template, or None."""
    scene = context.scene
    templates = scene.anvil_prefab_templates
    idx = scene.anvil_active_prefab_template_index
    if idx < 0 or idx >= len(templates):
        return None
    return templates[idx]


# ===================================================================
# Template Management Operators
# ===================================================================


class ANVIL_OT_add_prefab_template(bpy.types.Operator):
    """Add a new prefab template to the scene"""

    bl_idname = "anvil.add_prefab_template"
    bl_label = "Add Prefab Template"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates

        existing = {t.template_name for t in templates}
        name = _unique_name("New Prefab", existing)

        tmpl = templates.add()
        tmpl.template_name = name
        tmpl.category = "General"

        scene.anvil_active_prefab_template_index = len(templates) - 1

        debug_log(f"[Prefab] Added template '{name}'")
        return {"FINISHED"}


class ANVIL_OT_remove_prefab_template(bpy.types.Operator):
    """Remove the active prefab template"""

    bl_idname = "anvil.remove_prefab_template"
    bl_label = "Remove Prefab Template"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates
        idx = scene.anvil_active_prefab_template_index

        if idx < 0 or idx >= len(templates):
            self.report({"WARNING"}, "No template selected")
            return {"CANCELLED"}

        template_name = templates[idx].template_name

        # Warn about existing instances
        instance_count = sum(
            1
            for obj in scene.objects
            if getattr(obj, "anvil_prefab_type", "") == template_name
        )
        if instance_count:
            self.report(
                {"WARNING"},
                f"Removed template '{template_name}' - "
                f"{instance_count} object(s) in the scene still reference it",
            )

        templates.remove(idx)
        scene.anvil_active_prefab_template_index = min(idx, len(templates) - 1)

        debug_log(f"[Prefab] Removed template '{template_name}'")
        return {"FINISHED"}


class ANVIL_OT_duplicate_prefab_template(bpy.types.Operator):
    """Duplicate the active prefab template"""

    bl_idname = "anvil.duplicate_prefab_template"
    bl_label = "Duplicate Prefab Template"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates
        idx = scene.anvil_active_prefab_template_index

        if idx < 0 or idx >= len(templates):
            self.report({"WARNING"}, "No template selected")
            return {"CANCELLED"}

        src = templates[idx]
        existing = {t.template_name for t in templates}
        new_name = _unique_name(f"{src.template_name}.copy", existing)

        dst = templates.add()
        dst.template_name = new_name
        dst.category = src.category
        dst.is_trigger = src.is_trigger
        dst.color = src.color[:]
        if src.proxy_mesh:
            dst.proxy_mesh = src.proxy_mesh

        for src_field in src.fields:
            df = dst.fields.add()
            df.field_name = src_field.field_name
            df.field_type = src_field.field_type
            df.default_string = src_field.default_string
            df.default_float = src_field.default_float
            df.default_int = src_field.default_int
            df.default_bool = src_field.default_bool
            df.description = src_field.description

        scene.anvil_active_prefab_template_index = len(templates) - 1

        debug_log(f"[Prefab] Duplicated template '{src.template_name}' -> '{new_name}'")
        return {"FINISHED"}


class ANVIL_OT_add_prefab_field(bpy.types.Operator):
    """Add a new field to the active prefab template"""

    bl_idname = "anvil.add_prefab_field"
    bl_label = "Add Prefab Field"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates
        idx = scene.anvil_active_prefab_template_index

        if idx < 0 or idx >= len(templates):
            self.report({"WARNING"}, "No template selected")
            return {"CANCELLED"}

        tmpl = templates[idx]
        existing = {f.field_name for f in tmpl.fields}
        name = _unique_name("new_field", existing)

        field = tmpl.fields.add()
        field.field_name = name
        field.field_type = "STRING"

        tmpl.active_field_index = len(tmpl.fields) - 1

        debug_log(f"[Prefab] Added field '{name}' to template '{tmpl.template_name}'")
        return {"FINISHED"}


class ANVIL_OT_remove_prefab_field(bpy.types.Operator):
    """Remove the active field from the active prefab template"""

    bl_idname = "anvil.remove_prefab_field"
    bl_label = "Remove Prefab Field"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates
        t_idx = scene.anvil_active_prefab_template_index

        if t_idx < 0 or t_idx >= len(templates):
            self.report({"WARNING"}, "No template selected")
            return {"CANCELLED"}

        tmpl = templates[t_idx]
        f_idx = tmpl.active_field_index

        if f_idx < 0 or f_idx >= len(tmpl.fields):
            self.report({"WARNING"}, "No field selected")
            return {"CANCELLED"}

        removed_name = tmpl.fields[f_idx].field_name
        tmpl.fields.remove(f_idx)
        tmpl.active_field_index = min(f_idx, len(tmpl.fields) - 1)

        debug_log(
            f"[Prefab] Removed field '{removed_name}' from template '{tmpl.template_name}'"
        )
        return {"FINISHED"}


class ANVIL_OT_move_prefab_field(bpy.types.Operator):
    """Move the active field up or down in the list"""

    bl_idname = "anvil.move_prefab_field"
    bl_label = "Move Prefab Field"
    bl_options = {"REGISTER", "UNDO"}

    direction: EnumProperty(
        name="Direction",
        items=[
            ("UP", "Up", "Move field up"),
            ("DOWN", "Down", "Move field down"),
        ],
        default="UP",
    )

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates
        t_idx = scene.anvil_active_prefab_template_index

        if t_idx < 0 or t_idx >= len(templates):
            self.report({"WARNING"}, "No template selected")
            return {"CANCELLED"}

        tmpl = templates[t_idx]
        f_idx = tmpl.active_field_index
        num_fields = len(tmpl.fields)

        if f_idx < 0 or f_idx >= num_fields:
            self.report({"WARNING"}, "No field selected")
            return {"CANCELLED"}

        if self.direction == "UP" and f_idx > 0:
            tmpl.fields.move(f_idx, f_idx - 1)
            tmpl.active_field_index = f_idx - 1
        elif self.direction == "DOWN" and f_idx < num_fields - 1:
            tmpl.fields.move(f_idx, f_idx + 1)
            tmpl.active_field_index = f_idx + 1
        else:
            return {"CANCELLED"}

        return {"FINISHED"}


# ===================================================================
# Prefab Placement Tool (WorkSpaceTool + Modal)
# ===================================================================


# ---------------------------------------------------------------------------
# Entity link debug-line drawing
# ---------------------------------------------------------------------------

_LINK_LINE_COLOR = (0.2, 0.8, 1.0, 0.7)
_LINK_LINE_WIDTH = 2.0
_link_draw_handler = None


def _draw_entity_links():
    """Draw debug lines between linked prefabs in the 3D viewport."""
    scene = bpy.context.scene
    if scene is None:
        return
    props = getattr(scene, "level_design_props", None)
    if props is None or not props.show_entity_links:
        return

    # Only draw links involving selected objects (outgoing + incoming)
    selected = bpy.context.selected_objects
    if not selected:
        return

    selected_set = set(selected)
    coords = []
    for obj in scene.objects:
        if not getattr(obj, "anvil_prefab_type", ""):
            continue
        src = obj.matrix_world.translation
        obj_selected = obj in selected_set
        for entry in obj.anvil_prefab_metadata:
            if entry.field_type == "PREFAB_REF" and entry.ref_object is not None:
                if obj_selected or entry.ref_object in selected_set:
                    coords.append(src.copy())
                    coords.append(entry.ref_object.matrix_world.translation.copy())
            elif entry.field_type == "PREFAB_REFS_ARRAY":
                for ref_entry in entry.ref_objects:
                    if ref_entry.ref_object is not None:
                        if obj_selected or ref_entry.ref_object in selected_set:
                            coords.append(src.copy())
                            coords.append(ref_entry.ref_object.matrix_world.translation.copy())

    if not coords:
        return

    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    batch = batch_for_shader(shader, "LINES", {"pos": coords})
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("NONE")
    gpu.state.line_width_set(_LINK_LINE_WIDTH)
    try:
        shader.bind()
        shader.uniform_float("color", _LINK_LINE_COLOR)
        batch.draw(shader)
    finally:
        gpu.state.blend_set("NONE")
        gpu.state.depth_test_set("NONE")
        gpu.state.line_width_set(1.0)


def _register_link_draw_handler():
    global _link_draw_handler
    if _link_draw_handler is not None:
        return
    _link_draw_handler = bpy.types.SpaceView3D.draw_handler_add(
        _draw_entity_links, (), "WINDOW", "POST_VIEW"
    )


def _unregister_link_draw_handler():
    global _link_draw_handler
    if _link_draw_handler is not None:
        try:
            bpy.types.SpaceView3D.draw_handler_remove(_link_draw_handler, "WINDOW")
        except Exception:
            pass
        _link_draw_handler = None


# Preview drawing constants
_CROSS_SIZE = 0.25
_CROSS_LINE_WIDTH = 2.0
_CIRCLE_SEGMENTS = 32
_CIRCLE_RADIUS = 0.3
_PREVIEW_COLOR = (0.2, 0.9, 0.4, 0.85)
_PREVIEW_COLOR_NO_HIT = (0.9, 0.3, 0.2, 0.5)
_DELETE_HIGHLIGHT_COLOR = (1.0, 0.15, 0.15, 0.7)
_NORMAL_LINE_LENGTH = 0.5
_NORMAL_LINE_COLOR = (0.3, 0.6, 1.0, 0.6)
_MOVE_HIGHLIGHT_COLOR = (1.0, 0.8, 0.1, 0.7)

_modal_running = False


class _PrefabPlacementPreview:
    """Manages GPU overlay drawing for the prefab placement tool.

    Draws a crosshair + circle at the placement location, a short normal
    line, and the template name as a label rendered via BLF.
    """

    def __init__(self):
        self._handlers = []
        self._handlers_2d = []
        self.placement_point = None
        self.placement_normal = None
        self.template_name = ""
        self.template_color = (0.2, 0.6, 1.0)
        self.has_hit = False
        # Nearest-prefab highlight for right-click delete
        self.delete_candidate = None  # bpy.types.Object or None
        # Nearest-prefab highlight for LMB drag-to-move
        self.move_candidate = None  # bpy.types.Object or None
        # Whether we are currently dragging a prefab
        self.is_dragging = False
        # Screen-space mouse position updated from modal (absolute pixel coords)
        self.mouse_abs_x = 0
        self.mouse_abs_y = 0

    def register(self):
        self.unregister()
        self._handlers.append(
            bpy.types.SpaceView3D.draw_handler_add(
                self._draw_3d, (), "WINDOW", "POST_VIEW"
            )
        )
        self._handlers_2d.append(
            bpy.types.SpaceView3D.draw_handler_add(
                self._draw_2d, (), "WINDOW", "POST_PIXEL"
            )
        )

    def unregister(self):
        for h in self._handlers:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(h, "WINDOW")
            except Exception:
                pass
        self._handlers.clear()
        for h in self._handlers_2d:
            try:
                bpy.types.SpaceView3D.draw_handler_remove(h, "WINDOW")
            except Exception:
                pass
        self._handlers_2d.clear()

    # ----- 3D drawing (world-space) ----- #

    def _draw_3d(self):
        if self.placement_point is None:
            return

        gpu.state.blend_set("ALPHA")
        gpu.state.depth_test_set("NONE")
        gpu.state.depth_mask_set(False)
        gpu.state.line_width_set(_CROSS_LINE_WIDTH)

        try:
            color = _PREVIEW_COLOR if self.has_hit else _PREVIEW_COLOR_NO_HIT
            self._draw_crosshair(self.placement_point, self.placement_normal, color)
            self._draw_circle(self.placement_point, self.placement_normal, color)

            if self.placement_normal and self.has_hit:
                self._draw_normal_line(self.placement_point, self.placement_normal)

            # Draw highlight ring on delete candidate
            if self.delete_candidate is not None:
                loc = self.delete_candidate.matrix_world.translation
                self._draw_circle(
                    loc, Vector((0, 0, 1)), _DELETE_HIGHLIGHT_COLOR, radius=0.45
                )

            # Draw highlight ring on move candidate (or dragged prefab)
            if self.is_dragging and self.move_candidate is not None:
                loc = self.move_candidate.matrix_world.translation
                self._draw_circle(
                    loc, Vector((0, 0, 1)), _MOVE_HIGHLIGHT_COLOR, radius=0.45
                )
            elif self.move_candidate is not None and self.delete_candidate is None:
                loc = self.move_candidate.matrix_world.translation
                self._draw_circle(
                    loc, Vector((0, 0, 1)), _MOVE_HIGHLIGHT_COLOR, radius=0.40
                )
        finally:
            gpu.state.blend_set("NONE")
            gpu.state.depth_test_set("NONE")
            gpu.state.depth_mask_set(True)
            gpu.state.line_width_set(1.0)

    def _draw_crosshair(self, center, normal, color):
        """Draw a 3D crosshair aligned to the surface."""
        if normal is None:
            normal = Vector((0, 0, 1))

        t1, t2 = _get_tangents(normal)
        half = _CROSS_SIZE

        verts = [
            center - t1 * half,
            center + t1 * half,
            center - t2 * half,
            center + t2 * half,
        ]

        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        batch = batch_for_shader(shader, "LINES", {"pos": [v[:] for v in verts]})
        shader.bind()
        shader.uniform_float("color", color)
        batch.draw(shader)

    def _draw_circle(self, center, normal, color, radius=None):
        """Draw a circle around *center* lying on the plane defined by *normal*."""
        import math

        if normal is None:
            normal = Vector((0, 0, 1))

        r = radius if radius is not None else _CIRCLE_RADIUS
        t1, t2 = _get_tangents(normal)

        verts = []
        for i in range(_CIRCLE_SEGMENTS):
            angle = 2.0 * math.pi * i / _CIRCLE_SEGMENTS
            pt = center + t1 * (r * math.cos(angle)) + t2 * (r * math.sin(angle))
            verts.append(pt[:])

        indices = []
        for i in range(_CIRCLE_SEGMENTS):
            indices.append((i, (i + 1) % _CIRCLE_SEGMENTS))

        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        batch = batch_for_shader(shader, "LINES", {"pos": verts}, indices=indices)
        shader.bind()
        shader.uniform_float("color", color)
        batch.draw(shader)

    def _draw_normal_line(self, center, normal):
        """Draw a short line along the hit normal."""
        end = center + normal * _NORMAL_LINE_LENGTH
        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        batch = batch_for_shader(shader, "LINES", {"pos": [center[:], end[:]]})
        shader.bind()
        shader.uniform_float("color", _NORMAL_LINE_COLOR)
        batch.draw(shader)

    # ----- 2D drawing (screen-space labels) ----- #

    def _draw_2d(self):
        """Draw the template name near the cursor in screen space.

        Only draws in the viewport the mouse is currently over, using
        stored absolute mouse coordinates to identify the correct region.
        """
        if not self.template_name:
            return

        # The draw callback fires for every 3D viewport.  We only want to
        # render the label in the one the mouse is actually hovering over.
        region = bpy.context.region
        if region is None:
            return

        rv3d = bpy.context.region_data
        if rv3d is None:
            return

        # Check whether the stored absolute mouse position falls inside
        # this particular draw-callback region.  If not, skip drawing so
        # the label doesn't appear in every viewport at once.
        mx, my = self.mouse_abs_x, self.mouse_abs_y
        if not (
            region.x <= mx < region.x + region.width
            and region.y <= my < region.y + region.height
        ):
            return

        # Project the 3D placement point into this region for positioning.
        if self.placement_point is not None:
            co_2d = location_3d_to_region_2d(region, rv3d, self.placement_point)
        else:
            co_2d = None

        # When there is no valid 3D hit, fall back to the region-local
        # mouse position so the label still tracks the cursor.
        if co_2d is None:
            local_x = mx - region.x
            local_y = my - region.y
            co_2d = Vector((local_x, local_y))

        import blf

        font_id = 0
        x = co_2d.x + 18
        y = co_2d.y - 8

        blf.size(font_id, 13)
        blf.color(font_id, *self.template_color, 1.0)
        blf.position(font_id, x, y, 0)
        blf.draw(font_id, self.template_name)


def _get_tangents(normal):
    """Return two orthogonal tangent vectors for *normal*."""
    n = normal.normalized()
    ref = (
        Vector((0, 0, 1)) if abs(n.dot(Vector((0, 0, 1)))) < 0.99 else Vector((1, 0, 0))
    )
    t1 = n.cross(ref).normalized()
    t2 = n.cross(t1).normalized()
    return t1, t2


def _tag_redraw():
    """Tag all 3D views for redraw."""
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type == "VIEW_3D":
                area.tag_redraw()


class ANVIL_OT_prefab_place_tool(bpy.types.Operator):
    """Activate the prefab placement tool. LMB places on surfaces, RMB deletes nearest prefab, ESC exits.
    Uses whichever template is selected in the Prefab Templates list."""

    bl_idname = "anvil.prefab_place_tool"
    bl_label = "Prefab Placement Tool"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        if not context.scene:
            return False
        return len(context.scene.anvil_prefab_templates) > 0

    # ---- lifecycle ---- #

    def invoke(self, context, event):
        global _modal_running

        # If the modal is already running, pass through so that
        # the existing modal handler (or the UI) receives the event.
        if _modal_running:
            return {"PASS_THROUGH"}

        # If the mouse is not over a 3D viewport WINDOW region, let
        # Blender handle the event (e.g. sidebar clicks).
        if _find_3d_region_under_mouse(context, event)[0] is None:
            return {"PASS_THROUGH"}

        self._template = _get_active_template(context)

        if self._template is None:
            self.report({"WARNING"}, "No template selected in the list")
            return {"CANCELLED"}

        self._template_name = self._template.template_name

        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")

        self._placed_count = 0
        self._deleted_count = 0
        self._moved_count = 0

        self._dragging = False
        self._drag_obj = None
        self._drag_start_location = None

        self._preview = _PrefabPlacementPreview()
        self._preview.template_name = self._template_name
        self._preview.template_color = tuple(self._template.color[:3])
        self._preview.register()

        self._update_preview(context, event)

        context.window.cursor_modal_set("CROSSHAIR")

        self._update_header(context)

        _modal_running = True
        context.window_manager.modal_handler_add(self)
        _tag_redraw()
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        # ---- auto-finish if the active tool changed away from ours ---- #
        if not self._is_our_tool_active(context):
            self._finish(context)
            return {"FINISHED"}

        # ---- check if selected template changed ---- #
        current_tmpl = _get_active_template(context)
        if (
            current_tmpl is not None
            and current_tmpl.template_name != self._template_name
        ):
            self._template = current_tmpl
            self._template_name = current_tmpl.template_name
            self._preview.template_name = self._template_name
            self._preview.template_color = tuple(current_tmpl.color[:3])
            self._update_header(context)

        # Check whether the mouse is over a 3D viewport WINDOW region.
        # If not (e.g. over sidebar, toolbar, header, or another editor),
        # we let Blender handle the event so the UI remains interactive.
        mouse_over_3d = _find_3d_region_under_mouse(context, event)[0] is not None

        # ---- mouse move ---- #
        if event.type == "MOUSEMOVE":
            if self._dragging and self._drag_obj is not None:
                self._update_drag(context, event)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            if mouse_over_3d:
                self._update_preview(context, event)
                _tag_redraw()
            return {"PASS_THROUGH"}

        # ---- LMB press: drag existing or place new (only over 3D viewport) ---- #
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            if mouse_over_3d:
                nearby = _find_nearest_prefab(context, event, max_distance=80)
                if nearby is not None:
                    self._start_drag(context, event, nearby)
                    _tag_redraw()
                    return {"RUNNING_MODAL"}
                self._place_prefab(context, event)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            # Over UI - let Blender handle it (button clicks, list selection, etc.)
            return {"PASS_THROUGH"}

        # ---- LMB release: finish drag ---- #
        if event.type == "LEFTMOUSE" and event.value == "RELEASE":
            if self._dragging:
                self._end_drag(context, event)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            return {"PASS_THROUGH"}

        # ---- RMB press: delete nearest prefab (only over 3D viewport) ---- #
        if event.type == "RIGHTMOUSE" and event.value == "PRESS":
            if self._dragging:
                # Cancel the drag - restore original position
                self._cancel_drag(context)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            if mouse_over_3d:
                self._delete_nearest_prefab(context, event)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            return {"PASS_THROUGH"}

        # ---- ESC: cancel drag or finish ---- #
        if event.type == "ESC" and event.value == "PRESS":
            if self._dragging:
                self._cancel_drag(context)
                _tag_redraw()
                return {"RUNNING_MODAL"}
            self._finish(context)
            return {"FINISHED"}

        # ---- Everything else: pass through ---- #
        # This allows scroll-zoom, middle-mouse orbit, keyboard shortcuts,
        # tool switching, and all other Blender interactions to work normally.
        return {"PASS_THROUGH"}

    # ---- internal ---- #

    def _update_preview(self, context, event):
        """Raycast from mouse and update the preview overlay."""
        loc, normal = _raycast_placement(context, event)
        self._preview.placement_point = loc
        self._preview.placement_normal = normal
        self._preview.has_hit = loc is not None

        # Store absolute mouse position for the 2D draw callback
        self._preview.mouse_abs_x = event.mouse_x
        self._preview.mouse_abs_y = event.mouse_y

        self._preview.delete_candidate = _find_nearest_prefab(
            context, event, max_distance=80
        )
        self._preview.move_candidate = _find_nearest_prefab(
            context, event, max_distance=80
        )

    def _place_prefab(self, context, event):
        """Place a new prefab instance at the current raycast location."""
        if self._template is None:
            self.report({"WARNING"}, "No template selected")
            return

        loc, normal = _raycast_placement(context, event)
        if loc is None:
            self.report({"WARNING"}, "No valid placement surface")
            return

        loc = _snap_location(context, loc)
        obj = _create_prefab_object(context, self._template, loc)

        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        context.view_layer.objects.active = obj

        self._placed_count += 1
        debug_log(
            f"[Prefab] Placed '{self._template_name}' at "
            f"({loc.x:.2f}, {loc.y:.2f}, {loc.z:.2f})"
        )
        self._update_header(context)

    def _start_drag(self, context, event, obj):
        """Begin dragging an existing prefab to move it."""
        self._dragging = True
        self._drag_obj = obj
        self._drag_start_location = obj.location.copy()
        self._preview.is_dragging = True
        self._preview.move_candidate = obj

        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        context.view_layer.objects.active = obj

        debug_log(f"[Prefab] Started dragging '{obj.name}'")

    def _update_drag(self, context, event):
        """Update the dragged prefab position via raycast."""
        loc, normal = _raycast_placement(context, event, exclude_obj=self._drag_obj)

        self._preview.placement_point = loc
        self._preview.placement_normal = normal
        self._preview.has_hit = loc is not None
        self._preview.mouse_abs_x = event.mouse_x
        self._preview.mouse_abs_y = event.mouse_y

        if loc is not None and self._drag_obj is not None:
            self._drag_obj.location = _snap_location(context, loc)

    def _end_drag(self, context, event):
        """Finalize the drag, placing the prefab at its current position."""
        if self._drag_obj is not None:
            loc = self._drag_obj.location
            debug_log(
                f"[Prefab] Moved '{self._drag_obj.name}' to "
                f"({loc.x:.2f}, {loc.y:.2f}, {loc.z:.2f})"
            )
            self._moved_count += 1
            self._update_header(context)

        self._dragging = False
        self._drag_obj = None
        self._drag_start_location = None
        self._preview.is_dragging = False
        self._preview.move_candidate = None

    def _cancel_drag(self, context):
        """Cancel the drag and restore the prefab to its original position."""
        if self._drag_obj is not None and self._drag_start_location is not None:
            self._drag_obj.location = self._drag_start_location
            debug_log(f"[Prefab] Cancelled drag of '{self._drag_obj.name}'")

        self._dragging = False
        self._drag_obj = None
        self._drag_start_location = None
        self._preview.is_dragging = False
        self._preview.move_candidate = None

    def _delete_nearest_prefab(self, context, event):
        """Delete the prefab instance nearest to the mouse."""
        target = _find_nearest_prefab(context, event, max_distance=80)
        if target is None:
            return

        name = target.name
        _clear_proxy_children(target)
        bpy.data.objects.remove(target, do_unlink=True)
        self._deleted_count += 1
        debug_log(f"[Prefab] Deleted prefab '{name}'")
        self._update_header(context)

        self._preview.delete_candidate = None
        self._preview.move_candidate = None

    @staticmethod
    def _is_our_tool_active(context):
        """Return True if the Prefab Place workspace tool is still active."""
        workspace = context.workspace
        if workspace is None:
            return False
        tool = workspace.tools.from_space_view3d_mode("OBJECT")
        if tool is None:
            return False
        return tool.idname == ANVIL_TOOL_prefab_place.bl_idname

    def _update_header(self, context):
        context.area.header_text_set(
            f"Prefab Tool: {self._template_name}  |  "
            f"LMB: Place / Drag to move  |  RMB: Delete nearest  |  "
            f"ESC/Enter: Finish  |  "
            f"Placed: {self._placed_count}  Moved: {self._moved_count}  "
            f"Deleted: {self._deleted_count}"
        )

    def _finish(self, context):
        """Clean up preview and restore state."""
        global _modal_running
        self._preview.unregister()
        context.window.cursor_modal_restore()
        context.area.header_text_set(None)
        _modal_running = False
        _tag_redraw()
        self.report(
            {"INFO"},
            f"Prefab tool finished - placed {self._placed_count}, "
            f"moved {self._moved_count}, deleted {self._deleted_count}",
        )


# ---------------------------------------------------------------------------
# WorkSpaceTool definition - adds a toggle button to the left toolbar
# ---------------------------------------------------------------------------


class ANVIL_TOOL_prefab_place(bpy.types.WorkSpaceTool):
    bl_space_type = "VIEW_3D"
    bl_context_mode = "OBJECT"

    bl_idname = "anvil.prefab_place"
    bl_label = "Prefab Place"
    bl_description = (
        "Click to place prefab instances on surfaces. "
        "Uses the template selected in the Prefab Templates list"
    )
    bl_icon = "ops.generic.select_circle"

    bl_keymap = (
        ("anvil.prefab_place_tool", {"type": "LEFTMOUSE", "value": "PRESS"}, None),
    )


# ===================================================================
# Instance Operators (non-modal)
# ===================================================================


class ANVIL_OT_sync_prefab_fields(bpy.types.Operator):
    """Synchronize prefab instance fields with their template definitions"""

    bl_idname = "anvil.sync_prefab_fields"
    bl_label = "Sync Prefab Fields"
    bl_options = {"REGISTER", "UNDO"}

    template_name: EnumProperty(
        name="Template",
        description="Template to sync (leave as ALL to sync every template)",
        items=_get_sync_template_items,
    )

    remove_orphans: BoolProperty(
        name="Remove Orphan Fields",
        description="Remove fields on instances that no longer exist in the template",
        default=True,
    )

    def execute(self, context):
        scene = context.scene
        templates = scene.anvil_prefab_templates

        # Build a lookup of template name -> template
        template_map = {}
        for tmpl in templates:
            if self.template_name == "ALL" or tmpl.template_name == self.template_name:
                template_map[tmpl.template_name] = tmpl

        if not template_map:
            self.report({"WARNING"}, "No matching templates found")
            return {"CANCELLED"}

        updated_count = 0

        # Snapshot the object list so we can safely modify the scene
        # (replacing Empties with mesh objects) during iteration.
        objects_to_sync = []
        for obj in scene.objects:
            ptype = getattr(obj, "anvil_prefab_type", "")
            if ptype != "" and ptype in template_map:
                objects_to_sync.append(obj)

        for obj in objects_to_sync:
            tmpl = template_map[obj.anvil_prefab_type]

            # ── Legacy: convert MESH instances to EMPTYs ──
            if obj.type == "MESH":
                debug_log(
                    f"[Prefab] Converting legacy mesh '{obj.name}' to empty"
                )
                new_obj = bpy.data.objects.new(obj.name, None)
                new_obj.empty_display_type = "CUBE"
                new_obj.empty_display_size = 0.5
                new_obj.color = (*tmpl.color[:3], 1.0)
                obj = _replace_object(obj, new_obj)

            # ── Sync proxy hierarchy ──
            _clear_proxy_children(obj)
            if tmpl.proxy_mesh:
                coll = (
                    obj.users_collection[0]
                    if obj.users_collection
                    else context.scene.collection
                )
                _instance_proxy_hierarchy(coll, obj, tmpl.proxy_mesh)

            metadata = obj.anvil_prefab_metadata

            existing: dict[str, int] = {}
            for i, entry in enumerate(metadata):
                existing[entry.field_name] = i

            template_field_names = {f.field_name for f in tmpl.fields}

            # Add missing fields with defaults, update type if changed
            for field_def in tmpl.fields:
                if field_def.field_name not in existing:
                    entry = metadata.add()
                    entry.field_name = field_def.field_name
                    entry.field_type = field_def.field_type
                    if field_def.field_type == "STRING":
                        entry.value_string = field_def.default_string
                    elif field_def.field_type == "FLOAT":
                        entry.value_float = field_def.default_float
                    elif field_def.field_type == "INT":
                        entry.value_int = field_def.default_int
                    elif field_def.field_type == "BOOL":
                        entry.value_bool = field_def.default_bool
                    elif field_def.field_type == "PREFAB_REF":
                        entry.value_string = field_def.default_string
                else:
                    # Field exists - update type if it changed
                    entry = metadata[existing[field_def.field_name]]
                    if entry.field_type != field_def.field_type:
                        debug_log(
                            f"[Prefab] Updating field type '{entry.field_name}' "
                            f"on '{obj.name}': {entry.field_type} -> {field_def.field_type}"
                        )
                        entry.field_type = field_def.field_type
                        # Reset value to default for the new type
                        entry.value_string = ""
                        entry.value_float = 0.0
                        entry.value_int = 0
                        entry.value_bool = False
                        entry.ref_object = None
                        entry.ref_objects.clear()
                        if field_def.field_type == "STRING":
                            entry.value_string = field_def.default_string
                        elif field_def.field_type == "FLOAT":
                            entry.value_float = field_def.default_float
                        elif field_def.field_type == "INT":
                            entry.value_int = field_def.default_int
                        elif field_def.field_type == "BOOL":
                            entry.value_bool = field_def.default_bool

            # Remove orphan fields (iterate in reverse to safely remove)
            if self.remove_orphans:
                i = len(metadata) - 1
                while i >= 0:
                    if metadata[i].field_name not in template_field_names:
                        debug_log(
                            f"[Prefab] Removing orphan field '{metadata[i].field_name}' "
                            f"from '{obj.name}'"
                        )
                        metadata.remove(i)
                    i -= 1

            obj.color = (*tmpl.color[:3], 1.0)

            updated_count += 1

        self.report({"INFO"}, f"Synced {updated_count} prefab instance(s)")
        debug_log(f"[Prefab] Synced fields for {updated_count} object(s)")
        return {"FINISHED"}


class ANVIL_OT_add_prefab_ref_array_entry(bpy.types.Operator):
    """Add an empty entry to a PREFAB_REFS_ARRAY field"""

    bl_idname = "anvil.add_prefab_ref_array_entry"
    bl_label = "Add Reference Entry"
    bl_options = {"REGISTER", "UNDO"}

    field_name: StringProperty(name="Field Name")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and getattr(obj, "anvil_prefab_type", "") != ""

    def execute(self, context):
        obj = context.active_object
        for entry in obj.anvil_prefab_metadata:
            if entry.field_name == self.field_name and entry.field_type == "PREFAB_REFS_ARRAY":
                entry.ref_objects.add()
                return {"FINISHED"}
        self.report({"WARNING"}, f"Field '{self.field_name}' not found")
        return {"CANCELLED"}


class ANVIL_OT_remove_prefab_ref_array_entry(bpy.types.Operator):
    """Remove an entry from a PREFAB_REFS_ARRAY field"""

    bl_idname = "anvil.remove_prefab_ref_array_entry"
    bl_label = "Remove Reference Entry"
    bl_options = {"REGISTER", "UNDO"}

    field_name: StringProperty(name="Field Name")
    index: bpy.props.IntProperty(name="Index", default=0)

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and getattr(obj, "anvil_prefab_type", "") != ""

    def execute(self, context):
        obj = context.active_object
        for entry in obj.anvil_prefab_metadata:
            if entry.field_name == self.field_name and entry.field_type == "PREFAB_REFS_ARRAY":
                if 0 <= self.index < len(entry.ref_objects):
                    entry.ref_objects.remove(self.index)
                    return {"FINISHED"}
                self.report({"WARNING"}, f"Index {self.index} out of range")
                return {"CANCELLED"}
        self.report({"WARNING"}, f"Field '{self.field_name}' not found")
        return {"CANCELLED"}


class ANVIL_OT_clear_prefab_refs_array(bpy.types.Operator):
    """Clear all entries from a PREFAB_REFS_ARRAY field"""

    bl_idname = "anvil.clear_prefab_refs_array"
    bl_label = "Clear All References"
    bl_options = {"REGISTER", "UNDO"}

    field_name: StringProperty(name="Field Name")

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and getattr(obj, "anvil_prefab_type", "") != ""

    def execute(self, context):
        obj = context.active_object
        for entry in obj.anvil_prefab_metadata:
            if entry.field_name == self.field_name and entry.field_type == "PREFAB_REFS_ARRAY":
                entry.ref_objects.clear()
                return {"FINISHED"}
        self.report({"WARNING"}, f"Field '{self.field_name}' not found")
        return {"CANCELLED"}


class ANVIL_OT_clear_prefab_ref(bpy.types.Operator):
    """Clear a PREFAB_REF field on the active object"""

    bl_idname = "anvil.clear_prefab_ref"
    bl_label = "Clear Prefab Reference"
    bl_options = {"REGISTER", "UNDO"}

    field_name: StringProperty(
        name="Field Name",
        description="Name of the PREFAB_REF field to clear",
    )

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        return obj is not None and getattr(obj, "anvil_prefab_type", "") != ""

    def execute(self, context):
        obj = context.active_object
        metadata = obj.anvil_prefab_metadata

        for entry in metadata:
            if entry.field_name == self.field_name and entry.field_type == "PREFAB_REF":
                entry.value_string = ""
                entry.ref_object = None
                debug_log(
                    f"[Prefab] Cleared ref field '{self.field_name}' on '{obj.name}'"
                )
                self.report({"INFO"}, f"Cleared reference '{self.field_name}'")
                return {"FINISHED"}

        self.report(
            {"WARNING"},
            f"PREFAB_REF field '{self.field_name}' not found on '{obj.name}'",
        )
        return {"CANCELLED"}


# ===================================================================
# Registration
# ===================================================================

classes = (
    ANVIL_OT_add_prefab_template,
    ANVIL_OT_remove_prefab_template,
    ANVIL_OT_duplicate_prefab_template,
    ANVIL_OT_add_prefab_field,
    ANVIL_OT_remove_prefab_field,
    ANVIL_OT_move_prefab_field,
    ANVIL_OT_prefab_place_tool,

    ANVIL_OT_sync_prefab_fields,

    ANVIL_OT_add_prefab_ref_array_entry,
    ANVIL_OT_remove_prefab_ref_array_entry,
    ANVIL_OT_clear_prefab_refs_array,
    ANVIL_OT_clear_prefab_ref,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.utils.register_tool(
        ANVIL_TOOL_prefab_place,
        after={"builtin.cursor"},
        separator=True,
    )
    _register_link_draw_handler()


def unregister():
    _unregister_link_draw_handler()
    bpy.utils.unregister_tool(ANVIL_TOOL_prefab_place)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
