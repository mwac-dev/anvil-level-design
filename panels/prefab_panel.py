import bpy
from bpy.types import Panel, UIList

from ..utils import is_level_design_workspace

# ─────────────────────────────────────────────
#  UILists
# ─────────────────────────────────────────────


class ANVIL_UL_prefab_template_list(UIList):
    """UIList for prefab templates."""

    bl_idname = "ANVIL_UL_prefab_template_list"

    def draw_item(
        self, context, layout, data, item, icon, active_data, active_property, index
    ):
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            sub = row.row(align=True)
            sub.scale_x = 0.3
            sub.prop(item, "color", text="")
            if item.category:
                row.label(text=f"{item.template_name} ({item.category})")
            else:
                row.label(text=item.template_name)
        elif self.layout_type == "GRID":
            layout.alignment = "CENTER"
            layout.label(text=item.template_name)


class ANVIL_UL_prefab_field_list(UIList):
    """UIList for prefab field definitions."""

    bl_idname = "ANVIL_UL_prefab_field_list"

    def draw_item(
        self, context, layout, data, item, icon, active_data, active_property, index
    ):
        if self.layout_type in {"DEFAULT", "COMPACT"}:
            row = layout.row(align=True)
            row.label(text=f"{item.field_name}  [{item.field_type}]")
        elif self.layout_type == "GRID":
            layout.alignment = "CENTER"
            layout.label(text=item.field_name)


# ─────────────────────────────────────────────
#  Panels
# ─────────────────────────────────────────────


class ANVIL_PT_prefab_stamp(Panel):
    """Activate the prefab placement tool to place instances in the scene."""

    bl_label = "Place Prefab"
    bl_idname = "ANVIL_PT_prefab_stamp"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Anvil (Prefabs)"
    bl_order = 0

    @classmethod
    def poll(cls, context):
        return is_level_design_workspace()

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        templates = scene.anvil_prefab_templates
        idx = scene.anvil_active_prefab_template_index

        if len(templates) == 0:
            layout.label(text="Define templates below first", icon="INFO")
        else:
            if 0 <= idx < len(templates):
                tmpl = templates[idx]
                row = layout.row(align=True)
                row.label(text=f"Active: {tmpl.template_name}", icon="OBJECT_DATA")
            else:
                layout.label(text="No template selected", icon="INFO")

            layout.separator()
            layout.label(
                text="Use the Prefab Place tool in the left toolbar",
                icon="CURSOR",
            )
            layout.label(
                text="LMB: Place  |  RMB: Delete  |  ESC: Exit",
            )


class ANVIL_PT_prefab_templates(Panel):
    """Manage prefab template definitions and their fields."""

    bl_label = "Prefab Templates"
    bl_idname = "ANVIL_PT_prefab_templates"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Anvil (Prefabs)"
    bl_order = 1

    @classmethod
    def poll(cls, context):
        return is_level_design_workspace()

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        # ── Template List ──
        row = layout.row()
        row.template_list(
            "ANVIL_UL_prefab_template_list",
            "",
            scene,
            "anvil_prefab_templates",
            scene,
            "anvil_active_prefab_template_index",
            rows=4,
        )

        col = row.column(align=True)
        col.operator("anvil.add_prefab_template", icon="ADD", text="")
        col.operator("anvil.remove_prefab_template", icon="REMOVE", text="")
        col.separator()
        col.operator("anvil.duplicate_prefab_template", icon="DUPLICATE", text="")

        # ── Selected Template Settings ──
        templates = scene.anvil_prefab_templates
        idx = scene.anvil_active_prefab_template_index

        if idx < 0 or idx >= len(templates):
            return

        template = templates[idx]

        layout.separator()
        layout.label(text="Template Settings", icon="PREFERENCES")

        box = layout.box()
        box.prop(template, "template_name", text="Name")
        box.prop(template, "category", text="Category")
        box.prop(template, "is_trigger", text="Is Trigger")
        box.prop(template, "color", text="Color")
        box.prop(template, "proxy_mesh", text="Proxy Object")

        # ── Fields ──
        layout.separator()
        layout.label(text="Fields", icon="PRESET")

        row = layout.row()
        row.template_list(
            "ANVIL_UL_prefab_field_list",
            "",
            template,
            "fields",
            template,
            "active_field_index",
            rows=3,
        )

        col = row.column(align=True)
        col.operator("anvil.add_prefab_field", icon="ADD", text="")
        col.operator("anvil.remove_prefab_field", icon="REMOVE", text="")
        col.separator()
        op_up = col.operator("anvil.move_prefab_field", icon="TRIA_UP", text="")
        op_up.direction = "UP"
        op_down = col.operator("anvil.move_prefab_field", icon="TRIA_DOWN", text="")
        op_down.direction = "DOWN"

        # ── Selected Field Settings ──
        fields = template.fields
        field_idx = template.active_field_index

        if field_idx >= 0 and field_idx < len(fields):
            field = fields[field_idx]

            field_box = layout.box()
            field_box.prop(field, "field_name", text="Field Name")
            field_box.prop(field, "field_type", text="Type")
            field_box.prop(field, "description", text="Description")

            ft = field.field_type
            if ft == "STRING":
                field_box.prop(field, "default_string", text="Default")
            elif ft == "FLOAT":
                field_box.prop(field, "default_float", text="Default")
            elif ft == "INT":
                field_box.prop(field, "default_int", text="Default")
            elif ft == "BOOL":
                field_box.prop(field, "default_bool", text="Default")
            elif ft == "PREFAB_REF":
                field_box.label(text="(set per instance)", icon="INFO")
            elif ft == "PREFAB_REFS_ARRAY":
                field_box.label(text="(array - set per instance)", icon="INFO")

        # ── Sync ──
        layout.separator()
        layout.label(text="Sync", icon="FILE_REFRESH")
        layout.operator_menu_enum(
            "anvil.sync_prefab_fields",
            "template_name",
            text="Sync Instances",
            icon="FILE_REFRESH",
        )


class ANVIL_PT_prefab_instance(Panel):
    """Inspect and edit prefab metadata on the active object."""

    bl_label = "Prefab Instance"
    bl_idname = "ANVIL_PT_prefab_instance"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Anvil (Prefabs)"
    bl_order = 2

    @classmethod
    def poll(cls, context):
        return is_level_design_workspace() and context.active_object is not None

    def draw(self, context):
        layout = self.layout
        obj = context.active_object

        prefab_type = obj.anvil_prefab_type

        # ── Not a prefab ──
        if not prefab_type:
            layout.label(text="Not a prefab instance", icon="INFO")
            return

        # ── Is a prefab ──
        box = layout.box()
        box.label(text=f"Type: {prefab_type}", icon="OBJECT_DATA")

        for entry in obj.anvil_prefab_metadata:
            ft = entry.field_type

            if ft == "STRING":
                layout.prop(entry, "value_string", text=entry.field_name)
            elif ft == "FLOAT":
                layout.prop(entry, "value_float", text=entry.field_name)
            elif ft == "INT":
                layout.prop(entry, "value_int", text=entry.field_name)
            elif ft == "BOOL":
                layout.prop(entry, "value_bool", text=entry.field_name)
            elif ft == "PREFAB_REF":
                row = layout.row(align=True)
                row.prop(entry, "ref_object", text=entry.field_name)
                op = row.operator("anvil.clear_prefab_ref", text="", icon="X")
                op.field_name = entry.field_name
            elif ft == "PREFAB_REFS_ARRAY":
                _draw_refs_array(layout, entry, obj)




def _draw_refs_array(layout, entry, obj):
    """Draw UI for a PREFAB_REFS_ARRAY field on a prefab instance."""
    arr_box = layout.box()

    header = arr_box.row(align=True)
    header.label(text=entry.field_name, icon="LINKED")

    count = len(entry.ref_objects)
    header.label(text=f"({count})")

    op_add = header.operator("anvil.add_prefab_ref_array_entry", text="", icon="ADD")
    op_add.field_name = entry.field_name

    if count > 0:
        op_clear = header.operator(
            "anvil.clear_prefab_refs_array", text="", icon="TRASH"
        )
        op_clear.field_name = entry.field_name

    for i, ref_entry in enumerate(entry.ref_objects):
        row = arr_box.row(align=True)
        row.prop(ref_entry, "ref_object", text=f"[{i}]")
        op_remove = row.operator(
            "anvil.remove_prefab_ref_array_entry", text="", icon="X"
        )
        op_remove.field_name = entry.field_name
        op_remove.index = i

    if count == 0:
        arr_box.label(text="(empty - click + to add)", icon="INFO")


class ANVIL_PT_prefab_links(Panel):
    """Show entity link references between prefab instances."""

    bl_label = "Prefab Links"
    bl_idname = "ANVIL_PT_prefab_links"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Anvil (Prefabs)"
    bl_order = 3
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return is_level_design_workspace()

    def draw(self, context):
        layout = self.layout
        scene = context.scene

        props = scene.level_design_props
        layout.prop(props, "show_entity_links", text="Show Link Lines")

        obj = context.active_object

        if obj is None or not obj.anvil_prefab_type:
            layout.label(text="Select a prefab to see links", icon="INFO")
            return

        # ── Outgoing References ──
        out_box = layout.box()
        out_box.label(text="Outgoing References", icon="FORWARD")

        has_outgoing = False
        for entry in obj.anvil_prefab_metadata:
            if entry.field_type == "PREFAB_REF" and entry.ref_object is not None:
                has_outgoing = True
                row = out_box.row()
                row.label(text=f"{entry.field_name} \u2192 {entry.ref_object.name}")
            elif entry.field_type == "PREFAB_REFS_ARRAY":
                for ref_entry in entry.ref_objects:
                    if ref_entry.ref_object is not None:
                        has_outgoing = True
                        row = out_box.row()
                        row.label(
                            text=f"{entry.field_name}[] \u2192 {ref_entry.ref_object.name}"
                        )

        if not has_outgoing:
            out_box.label(text="(none)")

        # ── Incoming References ──
        in_box = layout.box()
        in_box.label(text="Incoming References", icon="BACK")

        has_incoming = False
        for scene_obj in scene.objects:
            if not scene_obj.anvil_prefab_type:
                continue
            for entry in scene_obj.anvil_prefab_metadata:
                if entry.field_type == "PREFAB_REF" and entry.ref_object == obj:
                    has_incoming = True
                    row = in_box.row()
                    row.label(text=f"{scene_obj.name}.{entry.field_name} \u2192 this")
                elif entry.field_type == "PREFAB_REFS_ARRAY":
                    for ref_entry in entry.ref_objects:
                        if ref_entry.ref_object == obj:
                            has_incoming = True
                            row = in_box.row()
                            row.label(
                                text=f"{scene_obj.name}.{entry.field_name}[] \u2192 this"
                            )

        if not has_incoming:
            in_box.label(text="(none)")


# ─────────────────────────────────────────────
#  Registration
# ─────────────────────────────────────────────

classes = (
    ANVIL_UL_prefab_template_list,
    ANVIL_UL_prefab_field_list,
    ANVIL_PT_prefab_stamp,
    ANVIL_PT_prefab_templates,
    ANVIL_PT_prefab_instance,
    ANVIL_PT_prefab_links,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
