# Module imports.
if "bpy" in locals():
    import importlib
    importlib.reload(sanity_check)
    importlib.reload(blueprints)
    importlib.reload(uv_stack)
else:
    from .modules import sanity_check
    from .modules import blueprints
    from .modules import uv_stack

import bpy

addon_keymaps = []


def register():
    # Register the sub-modules
    sanity_check.register()
    blueprints.register()
    uv_stack.register()

    # Set up all hotkeys centrally
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if kc:
        # 3D View Keymaps
        km_3d = kc.keymaps.new(name="3D View", space_type="VIEW_3D")

        # Validation Hotkey (Ctrl + Shift + V)
        kmi_validate = km_3d.keymap_items.new("dae.run_sanity_check", type="V", value="PRESS", ctrl=True, shift=True)
        addon_keymaps.append((km_3d, kmi_validate))

        # Blueprint Hotkey (Ctrl + Shift + B)
        kmi_blueprint = km_3d.keymap_items.new("dae.import_blueprints", type="B", value="PRESS", ctrl=True, shift=True)
        addon_keymaps.append((km_3d, kmi_blueprint))

        # UV Editor Keymaps (Blender's internal UV Editor keymap uses space_type="EMPTY")
        km_uv = kc.keymaps.new(name="UV Editor", space_type="EMPTY")

        # UV Stack & Offset Hotkey (Ctrl + Shift + X)
        kmi_uv_stack = km_uv.keymap_items.new("dae.uv_stack_and_offset", type="X", value="PRESS", ctrl=True, shift=True)
        addon_keymaps.append((km_uv, kmi_uv_stack))

        # Select Stacked Group Hotkey (Ctrl + Alt + X)
        kmi_uv_select_stack = km_uv.keymap_items.new("dae.select_uv_stack_group", type="X", value="PRESS", ctrl=True, alt=True)
        addon_keymaps.append((km_uv, kmi_uv_select_stack))


def unregister():
    # Remove hotkeys
    wm = bpy.context.window_manager
    kc = wm.keyconfigs.addon
    if kc:
        for km, kmi in addon_keymaps:
            km.keymap_items.remove(kmi)
    addon_keymaps.clear()

    # Unregister the sub-modules
    sanity_check.unregister()
    blueprints.unregister()
    uv_stack.unregister()


if __name__ == "__main__":
    register()
