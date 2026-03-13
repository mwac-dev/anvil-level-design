from . import prefab_panel, uv_panel


def register():
    uv_panel.register()
    prefab_panel.register()


def unregister():
    prefab_panel.unregister()
    uv_panel.unregister()
