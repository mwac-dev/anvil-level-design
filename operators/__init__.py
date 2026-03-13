from . import (
    backface_select,
    box_builder,
    cube_cut,
    glb_export,
    grid_tools,
    level_export,
    material_tools,
    modal_draw,
    ortho_navigation,
    pixels_per_meter,
    prefab_ops,
    select_linked,
    texture_apply,
    uv_select_invalid,
    uv_tools,
    walk_navigation,
)


def register():
    texture_apply.register()
    uv_tools.register()
    grid_tools.register()
    walk_navigation.register()
    ortho_navigation.register()
    glb_export.register()
    level_export.register()
    material_tools.register()
    pixels_per_meter.register()
    modal_draw.register()
    cube_cut.register()
    box_builder.register()
    backface_select.register()
    select_linked.register()
    uv_select_invalid.register()
    prefab_ops.register()


def unregister():
    prefab_ops.unregister()
    uv_select_invalid.unregister()
    select_linked.unregister()
    backface_select.unregister()
    box_builder.unregister()
    cube_cut.unregister()
    modal_draw.unregister()
    pixels_per_meter.unregister()
    material_tools.unregister()
    level_export.unregister()
    glb_export.unregister()
    ortho_navigation.unregister()
    walk_navigation.unregister()
    grid_tools.unregister()
    uv_tools.unregister()
    texture_apply.unregister()
